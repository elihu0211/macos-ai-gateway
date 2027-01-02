// 原生 Go AI 閘道：單一無第三方相依執行檔，監聽 127.0.0.1:4000。
//
// 職責：
//  1. 虛擬金鑰驗證（常數時間比對）與每把金鑰的模型白名單（ACL）；
//  2. GET /v1/models 原生回傳標準 OpenAI ModelList（依金鑰 ACL 過濾，無前綴）；
//  3. POST /v1/chat/completions 僅解析 model 欄位，其餘請求主體（含所有 extra_body）與租戶標頭原樣串流轉送，
//     呼叫端斷線時透過 r.Context() 即時中止上游；
//  4. /v1/documents 與 /v1/documents/*（含 tus 分段續傳）零拷貝串流直通 OCR 服務並補上 X-Gateway-Route: documents；
//  5. 絕不記錄影像與辨識結果、無對外連線、無管理 API（其餘路徑一律回 404）。
package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

const defaultMaxBodyBytes = 40 << 20 // 40 MiB

var hexIDRe = regexp.MustCompile(`^[0-9a-f]+$`)

type keyEntry struct {
	ID     string   `json:"id"`
	Name   string   `json:"name"`
	Value  string   `json:"value"`
	Models []string `json:"models"`
}

type apiKey struct {
	id       string
	name     string
	secret   []byte
	allowAll bool
	allowed  map[string]struct{}
	isMaster bool
}

func (k *apiKey) mayUse(model string) bool {
	if k.allowAll {
		return true
	}
	_, ok := k.allowed[model]
	return ok
}

type gateway struct {
	masterKey   string
	keysFile    string
	keys        atomic.Pointer[[]apiKey]
	modelTarget map[string]string
	allModels   []string
	proxies     map[string]*httputil.ReverseProxy
	docsProxy   *httputil.ReverseProxy
	maxBody     int64
	logMu       sync.Mutex
	accessLog   io.Writer
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (sr *statusRecorder) WriteHeader(code int) {
	sr.status = code
	sr.ResponseWriter.WriteHeader(code)
}

func (sr *statusRecorder) Flush() {
	if f, ok := sr.ResponseWriter.(http.Flusher); ok {
		f.Flush()
	}
}

func (sr *statusRecorder) Unwrap() http.ResponseWriter {
	return sr.ResponseWriter
}

func (g *gateway) reloadKeys() (int, error) {
	keys, err := loadKeys(g.masterKey, g.keysFile)
	if err != nil {
		return 0, err
	}
	g.keys.Store(&keys)
	return len(keys), nil
}

type apiErrorBody struct {
	Message    string  `json:"message"`
	Type       string  `json:"type"`
	Param      *string `json:"param"`
	Code       string  `json:"code"`
	Retryable  bool    `json:"retryable"`
	RetryAfter *int    `json:"retry_after"`
}

func writeAPIError(w http.ResponseWriter, status int, message string) {
	errType := "invalid_request_error"
	code := "bad_request"
	retryable := false
	switch status {
	case http.StatusUnauthorized:
		code = "unauthenticated"
	case http.StatusForbidden:
		code = "forbidden"
	case http.StatusNotFound:
		code = "not_found"
	case http.StatusMethodNotAllowed:
		code = "method_not_allowed"
	case http.StatusRequestEntityTooLarge:
		code = "payload_too_large"
	case http.StatusServiceUnavailable:
		errType = "server_error"
		code = "service_unavailable"
		retryable = true
	case http.StatusInternalServerError:
		errType = "server_error"
		code = "internal_error"
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Del("Server")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]apiErrorBody{
		"error": {
			Message:   message,
			Type:      errType,
			Code:      code,
			Retryable: retryable,
		},
	})
}

func newReverseProxy(rawURL string, timeout time.Duration, markDocuments bool) (*httputil.ReverseProxy, error) {
	target, err := url.Parse(rawURL)
	if err != nil {
		return nil, err
	}
	transport := &http.Transport{
		Proxy: nil, // 本機 loopback 絕不經環境變數 proxy
		DialContext: (&net.Dialer{
			Timeout:   10 * time.Second,
			KeepAlive: 30 * time.Second,
		}).DialContext,
		ResponseHeaderTimeout: timeout,
		MaxIdleConns:          128,
		MaxIdleConnsPerHost:   64,
		IdleConnTimeout:       90 * time.Second,
	}
	proxy := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(target)
			r.Out.Host = target.Host
			r.Out.Header.Del("X-Gateway-Route")
			if markDocuments {
				r.Out.Header.Set("X-Gateway-Route", "documents")
			}
		},
		Transport:     transport,
		FlushInterval: -1, // SSE 與大檔串流即時輸出
		ModifyResponse: func(resp *http.Response) error {
			resp.Header.Del("Server")
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if errors.Is(err, context.Canceled) || r.Context().Err() != nil {
				return
			}
			// 絕不洩漏 127.0.0.1 或內部埠號
			writeAPIError(w, http.StatusServiceUnavailable, "the service cannot be reached, retry later")
		},
	}
	return proxy, nil
}

func loadKeys(masterKey string, keysFile string) ([]apiKey, error) {
	var out []apiKey
	if masterKey != "" {
		out = append(out, apiKey{
			name:     "master",
			secret:   []byte(masterKey),
			allowAll: true,
			isMaster: true,
		})
	}
	if keysFile == "" {
		return out, nil
	}
	raw, err := os.ReadFile(keysFile)
	if err != nil {
		if os.IsNotExist(err) {
			return out, nil
		}
		return nil, fmt.Errorf("read keys file: %w", err)
	}
	var entries []keyEntry
	if err := json.Unmarshal(raw, &entries); err != nil {
		return nil, fmt.Errorf("parse keys file: %w", err)
	}
	for i, e := range entries {
		if strings.TrimSpace(e.Value) == "" {
			return nil, fmt.Errorf("keys file entry %d has empty value", i+1)
		}
		id := strings.TrimSpace(e.ID)
		if id == "" {
			id = strings.TrimSpace(e.Name)
		}
		ak := apiKey{
			id:      id,
			name:    strings.TrimSpace(e.Name),
			secret:  []byte(e.Value),
			allowed: make(map[string]struct{}),
		}
		if len(e.Models) == 0 {
			ak.allowAll = true
		} else {
			for _, m := range e.Models {
				if m == "*" {
					ak.allowAll = true
					break
				}
				ak.allowed[m] = struct{}{}
			}
		}
		out = append(out, ak)
	}
	return out, nil
}

func extractToken(h http.Header) string {
	for _, name := range []string{"X-Litellm-Api-Key", "Authorization", "Api-Key", "X-Api-Key", "X-Bf-Vk"} {
		v := strings.TrimSpace(h.Get(name))
		if v == "" {
			continue
		}
		if strings.EqualFold(name, "Authorization") {
			if len(v) > 7 && strings.EqualFold(v[:7], "Bearer ") {
				return strings.TrimSpace(v[7:])
			}
		}
		return v
	}
	return ""
}

func (g *gateway) authenticate(r *http.Request) *apiKey {
	tok := extractToken(r.Header)
	if tok == "" {
		return nil
	}
	kp := g.keys.Load()
	if kp == nil {
		return nil
	}
	keys := *kp
	tb := []byte(tok)
	var matched *apiKey
	for i := range keys {
		if subtle.ConstantTimeCompare(tb, keys[i].secret) == 1 {
			matched = &keys[i]
		}
	}
	return matched
}

type accessLogEntry struct {
	TS        string `json:"ts"`
	Method    string `json:"method"`
	Path      string `json:"path"`
	Model     string `json:"model,omitempty"`
	Key       string `json:"key"`
	Status    int    `json:"status"`
	LatencyMS int64  `json:"latency_ms"`
}

func (g *gateway) logAccess(method, path, model, keyName string, status int, d time.Duration) {
	if g.accessLog == nil {
		return
	}
	if keyName == "" {
		keyName = "-"
	}
	b, err := json.Marshal(accessLogEntry{
		TS:        time.Now().UTC().Format(time.RFC3339),
		Method:    method,
		Path:      path,
		Model:     model,
		Key:       keyName,
		Status:    status,
		LatencyMS: d.Milliseconds(),
	})
	if err == nil {
		g.logMu.Lock()
		_, _ = g.accessLog.Write(append(b, '\n'))
		g.logMu.Unlock()
	}
}

func (g *gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Del("Server")
	path := r.URL.Path

	if (path == "/health/liveliness" || path == "/health/readiness") && r.Method == http.MethodGet {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"ok"}`))
		return
	}

	start := time.Now()
	rec := &statusRecorder{ResponseWriter: w, status: http.StatusOK}
	keyName := "-"
	model := ""
	defer func() {
		g.logAccess(r.Method, path, model, keyName, rec.status, time.Since(start))
	}()

	switch {
	case path == "/v1/models":
		if r.Method != http.MethodGet {
			writeAPIError(rec, http.StatusMethodNotAllowed, "method not allowed")
			return
		}
		keyName = g.handleModels(rec, r)
		return

	case path == "/key/info":
		if r.Method != http.MethodGet {
			writeAPIError(rec, http.StatusMethodNotAllowed, "method not allowed")
			return
		}
		keyName = g.handleKeyInfo(rec, r)
		return

	case path == "/v1/chat/completions":
		if r.Method != http.MethodPost {
			writeAPIError(rec, http.StatusMethodNotAllowed, "method not allowed")
			return
		}
		keyName, model = g.handleChatCompletions(rec, r)
		return

	case path == "/v1/documents" || strings.HasPrefix(path, "/v1/documents/"):
		if k := g.authenticate(r); k != nil {
			keyName = k.name
		}
		// 驗證 tus upload_id，防止路徑穿越
		if strings.HasPrefix(path, "/v1/documents/uploads/") {
			id := strings.TrimPrefix(path, "/v1/documents/uploads/")
			if id != "" && !hexIDRe.MatchString(id) {
				writeAPIError(rec, http.StatusNotFound, "no such upload")
				return
			}
		}
		g.docsProxy.ServeHTTP(rec, r)
		return

	default:
		writeAPIError(rec, http.StatusNotFound, "not found")
	}
}

func (g *gateway) handleModels(w http.ResponseWriter, r *http.Request) string {
	key := g.authenticate(r)
	if key == nil {
		writeAPIError(w, http.StatusUnauthorized, "invalid API key")
		return "-"
	}
	type modelObj struct {
		ID      string `json:"id"`
		Object  string `json:"object"`
		OwnedBy string `json:"owned_by"`
	}
	data := make([]modelObj, 0, len(g.allModels))
	for _, m := range g.allModels {
		if key.mayUse(m) {
			data = append(data, modelObj{ID: m, Object: "model", OwnedBy: "local"})
		}
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"object": "list",
		"data":   data,
	})
	return key.name
}

func (g *gateway) handleKeyInfo(w http.ResponseWriter, r *http.Request) string {
	key := g.authenticate(r)
	if key == nil {
		writeAPIError(w, http.StatusUnauthorized, "invalid API key")
		return "-"
	}
	if key.isMaster {
		writeAPIError(w, http.StatusNotFound, "master key has no key record")
		return key.name
	}
	models := make([]string, 0, len(g.allModels))
	for _, m := range g.allModels {
		if key.mayUse(m) {
			models = append(models, m)
		}
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"key": key.id,
		"info": map[string]any{
			"user_id": key.name,
			"models":  models,
		},
	})
	return key.name
}

func (g *gateway) handleChatCompletions(w http.ResponseWriter, r *http.Request) (string, string) {
	key := g.authenticate(r)
	if key == nil {
		writeAPIError(w, http.StatusUnauthorized, "invalid API key")
		return "-", ""
	}
	limited := io.LimitReader(r.Body, g.maxBody+1)
	body, err := io.ReadAll(limited)
	if err != nil {
		writeAPIError(w, http.StatusBadRequest, "failed to read request body")
		return key.name, ""
	}
	if int64(len(body)) > g.maxBody {
		writeAPIError(w, http.StatusRequestEntityTooLarge, "request body too large")
		return key.name, ""
	}
	var peek struct {
		Model string `json:"model"`
	}
	if err := json.Unmarshal(body, &peek); err != nil || strings.TrimSpace(peek.Model) == "" {
		writeAPIError(w, http.StatusBadRequest, "model is required")
		return key.name, ""
	}
	model := strings.TrimPrefix(peek.Model, "openai/")
	targetName, ok := g.modelTarget[model]
	if !ok {
		writeAPIError(w, http.StatusNotFound, fmt.Sprintf("unknown model %q", peek.Model))
		return key.name, model
	}
	if !key.mayUse(model) {
		writeAPIError(w, http.StatusForbidden, fmt.Sprintf("this key may not use model %q", model))
		return key.name, model
	}
	// 原樣還原請求主體（含所有 extra_body 欄位與租戶標頭）交給對應後端服務
	r.Body = io.NopCloser(bytes.NewReader(body))
	r.ContentLength = int64(len(body))
	g.proxies[targetName].ServeHTTP(w, r)
	return key.name, model
}

func envOr(name, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(name)); v != "" {
		return v
	}
	return fallback
}

func envInt(name string, fallback int) int {
	if v := strings.TrimSpace(os.Getenv(name)); v != "" {
		if n, err := strconv.Atoi(v); err == nil && n > 0 {
			return n
		}
	}
	return fallback
}

func buildGateway(masterKey, keysFile, ocrURL, redactURL, mlxURL string, ocrTO, redactTO, mlxTO time.Duration) (*gateway, error) {
	keys, err := loadKeys(masterKey, keysFile)
	if err != nil {
		return nil, err
	}
	ocrProxy, err := newReverseProxy(ocrURL, ocrTO, false)
	if err != nil {
		return nil, err
	}
	docsProxy, err := newReverseProxy(ocrURL, 3600*time.Second, true)
	if err != nil {
		return nil, err
	}
	redactProxy, err := newReverseProxy(redactURL, redactTO, false)
	if err != nil {
		return nil, err
	}
	mlxProxy, err := newReverseProxy(mlxURL, mlxTO, false)
	if err != nil {
		return nil, err
	}
	modelTarget := map[string]string{
		"apple-vision": "ocr",
		"pp-ocr":       "ocr",
		"auto-ocr":     "ocr",
		"sikadeer-ocr": "ocr",
		"hybrid-ocr":   "ocr",
		"redact":       "redact",
		"paddleocr-vl": "mlx-ocr",
		"uzhi-ocr":     "mlx-ocr",
	}
	allModels := make([]string, 0, len(modelTarget))
	for m := range modelTarget {
		allModels = append(allModels, m)
	}
	sort.Strings(allModels)

	gw := &gateway{
		masterKey:   masterKey,
		keysFile:    keysFile,
		modelTarget: modelTarget,
		allModels:   allModels,
		proxies: map[string]*httputil.ReverseProxy{
			"ocr":     ocrProxy,
			"redact":  redactProxy,
			"mlx-ocr": mlxProxy,
		},
		docsProxy: docsProxy,
		maxBody:   defaultMaxBodyBytes,
		accessLog: os.Stderr,
	}
	gw.keys.Store(&keys)
	return gw, nil
}

func main() {
	host := envOr("GATEWAY_HOST", "127.0.0.1")
	port := envOr("GATEWAY_PORT", "4000")
	masterKey := os.Getenv("LITELLM_MASTER_KEY")
	keysFile := envOr("BIFROST_KEYS_FILE", os.Getenv("GATEWAY_KEYS_FILE"))

	ocrURL := "http://127.0.0.1:" + envOr("OCR_PORT", "8001")
	redactURL := "http://127.0.0.1:" + envOr("REDACT_PORT", "8002")
	mlxURL := "http://127.0.0.1:" + envOr("MLX_OCR_PORT", "8004")

	ocrTO := time.Duration(envInt("OCR_REQUEST_TIMEOUT", 600)) * time.Second
	redactTO := time.Duration(envInt("REDACT_REQUEST_TIMEOUT", 900)) * time.Second
	mlxTO := time.Duration(envInt("MLX_OCR_REQUEST_TIMEOUT", 600)) * time.Second

	gw, err := buildGateway(masterKey, keysFile, ocrURL, redactURL, mlxURL, ocrTO, redactTO, mlxTO)
	if err != nil {
		log.Fatalf("gateway init failed: %v", err)
	}

	srv := &http.Server{
		Addr:              net.JoinHostPort(host, port),
		Handler:           gw,
		ReadHeaderTimeout: 30 * time.Second,
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	sighup := make(chan os.Signal, 1)
	signal.Notify(sighup, syscall.SIGHUP)
	defer signal.Stop(sighup)
	go func() {
		for {
			select {
			case <-ctx.Done():
				return
			case <-sighup:
				if n, err := gw.reloadKeys(); err != nil {
					log.Printf("key reload rejected (keeping existing keys): %v", err)
				} else {
					log.Printf("key reload applied (%d keys)", n)
				}
			}
		}
	}()

	go func() {
		<-ctx.Done()
		shutCtx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutCtx)
	}()

	log.Printf("native gateway listening on %s (%d keys, %d models)", srv.Addr, len(*gw.keys.Load()), len(gw.allModels))
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatalf("gateway exited: %v", err)
	}
}
