package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.buf.Write(p)
}

func (s *syncBuffer) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.buf.String()
}

func setupTestGateway(t *testing.T) (*httptest.Server, *map[string]any, *http.Header) {
	t.Helper()
	var gotBody map[string]any
	var gotHeaders http.Header

	ocrSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotHeaders = r.Header.Clone()
		if r.URL.Path == "/v1/documents/uploads" && r.Method == http.MethodOptions {
			w.Header().Set("Tus-Resumable", "1.0.0")
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if r.URL.Path == "/v1/documents" {
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"object":"list","data":[]}`))
			return
		}
		raw, _ := io.ReadAll(r.Body)
		_ = json.Unmarshal(raw, &gotBody)
		if gotBody["model"] == "pp-ocr" && gotBody["trigger_429"] == true {
			w.Header().Set("Retry-After", "7")
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusTooManyRequests)
			_, _ = w.Write([]byte(`{"error":{"message":"busy","code":"overloaded"}}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"chatcmpl-1","object":"chat.completion","choices":[{"message":{"role":"assistant","content":"ok"}}]}`))
	}))
	t.Cleanup(ocrSrv.Close)

	redactSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"redact-1","choices":[{"message":{"role":"assistant","content":"redacted"}}]}`))
	}))
	t.Cleanup(redactSrv.Close)

	mlxSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"mlx-1","choices":[{"message":{"role":"assistant","content":"mlx"}}]}`))
	}))
	t.Cleanup(mlxSrv.Close)

	dir := t.TempDir()
	keysPath := filepath.Join(dir, "keys.json")
	keysJSON := `[
		{"id":"vk-staging","name":"staging","value":"sk-bf-staging","models":["pp-ocr","hybrid-ocr"]},
		{"id":"vk-prod","name":"prod","value":"sk-legacy-prod","models":["*"]}
	]`
	if err := os.WriteFile(keysPath, []byte(keysJSON), 0o600); err != nil {
		t.Fatal(err)
	}

	gw, err := buildGateway("sk-master", keysPath, ocrSrv.URL, redactSrv.URL, mlxSrv.URL, 10*time.Second, 10*time.Second, 10*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	ts := httptest.NewServer(gw)
	t.Cleanup(ts.Close)
	return ts, &gotBody, &gotHeaders
}

func TestModelsContractAndACL(t *testing.T) {
	ts, _, _ := setupTestGateway(t)

	// 1. Staging key gets exact ModelList with only pp-ocr & hybrid-ocr
	req, _ := http.NewRequest(http.MethodGet, ts.URL+"/v1/models", nil)
	req.Header.Set("Authorization", "Bearer sk-bf-staging")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		t.Fatalf("want 200, got %d", resp.StatusCode)
	}
	var ml struct {
		Object string `json:"object"`
		Data   []struct {
			ID      string `json:"id"`
			Object  string `json:"object"`
			OwnedBy string `json:"owned_by"`
		} `json:"data"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&ml); err != nil {
		t.Fatal(err)
	}
	if ml.Object != "list" || len(ml.Data) != 2 || ml.Data[0].ID != "hybrid-ocr" || ml.Data[1].ID != "pp-ocr" {
		t.Fatalf("unexpected ModelList: %+v", ml)
	}

	// 2. Invalid key returns standard 401 aigw.errors JSON
	req2, _ := http.NewRequest(http.MethodGet, ts.URL+"/v1/models", nil)
	req2.Header.Set("Authorization", "Bearer sk-wrong")
	resp2, err := http.DefaultClient.Do(req2)
	if err != nil {
		t.Fatal(err)
	}
	defer resp2.Body.Close()
	if resp2.StatusCode != 401 {
		t.Fatalf("want 401, got %d", resp2.StatusCode)
	}
}

func TestChatPassthroughACLAndErrors(t *testing.T) {
	ts, gotBody, gotHeaders := setupTestGateway(t)

	// 1. Staging key calls pp-ocr with extra_body + tenant headers -> 200, all fields intact
	payload := `{"model":"pp-ocr","messages":[{"role":"user","content":"hi"}],"task":"markdown","dewarp":true,"banned_chars":"O0"}`
	req, _ := http.NewRequest(http.MethodPost, ts.URL+"/v1/chat/completions", bytes.NewBufferString(payload))
	req.Header.Set("Authorization", "Bearer sk-bf-staging")
	req.Header.Set("X-Tenant-Id", "tenant-1")
	req.Header.Set("X-Priority", "high")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != 200 {
		t.Fatalf("want 200, got %d", resp.StatusCode)
	}
	if (*gotBody)["task"] != "markdown" || (*gotBody)["dewarp"] != true || (*gotBody)["banned_chars"] != "O0" {
		t.Fatalf("extra_body lost: %+v", *gotBody)
	}
	if gotHeaders.Get("X-Tenant-Id") != "tenant-1" || gotHeaders.Get("X-Priority") != "high" {
		t.Fatalf("tenant headers lost: %+v", *gotHeaders)
	}

	// 2. Staging key calls redact -> 403 forbidden
	req403, _ := http.NewRequest(http.MethodPost, ts.URL+"/v1/chat/completions", bytes.NewBufferString(`{"model":"redact","messages":[]}`))
	req403.Header.Set("Authorization", "Bearer sk-bf-staging")
	resp403, _ := http.DefaultClient.Do(req403)
	resp403.Body.Close()
	if resp403.StatusCode != 403 {
		t.Fatalf("want 403 for redact on staging key, got %d", resp403.StatusCode)
	}

	// 3. Prod legacy sk- key calls redact -> 200
	reqProd, _ := http.NewRequest(http.MethodPost, ts.URL+"/v1/chat/completions", bytes.NewBufferString(`{"model":"redact","messages":[]}`))
	reqProd.Header.Set("Authorization", "Bearer sk-legacy-prod")
	respProd, _ := http.DefaultClient.Do(reqProd)
	respProd.Body.Close()
	if respProd.StatusCode != 200 {
		t.Fatalf("want 200 for redact on prod key, got %d", respProd.StatusCode)
	}

	// 4. Upstream 429 Retry-After preserved
	req429, _ := http.NewRequest(http.MethodPost, ts.URL+"/v1/chat/completions", bytes.NewBufferString(`{"model":"pp-ocr","trigger_429":true}`))
	req429.Header.Set("Authorization", "Bearer sk-bf-staging")
	resp429, _ := http.DefaultClient.Do(req429)
	resp429.Body.Close()
	if resp429.StatusCode != 429 || resp429.Header.Get("Retry-After") != "7" {
		t.Fatalf("want 429 Retry-After=7, got %d %q", resp429.StatusCode, resp429.Header.Get("Retry-After"))
	}
}

func TestDocumentsAndBlockedRoutes(t *testing.T) {
	ts, _, gotHeaders := setupTestGateway(t)

	// 1. /v1/documents/uploads OPTIONS -> 204 + X-Gateway-Route: documents
	req, _ := http.NewRequest(http.MethodOptions, ts.URL+"/v1/documents/uploads", nil)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != 204 || resp.Header.Get("Tus-Resumable") != "1.0.0" {
		t.Fatalf("want 204 Tus-Resumable=1.0.0, got %d", resp.StatusCode)
	}
	if gotHeaders.Get("X-Gateway-Route") != "documents" {
		t.Fatalf("want X-Gateway-Route=documents, got %q", gotHeaders.Get("X-Gateway-Route"))
	}

	// 2. /api/providers -> 404
	resp404, _ := http.Get(ts.URL + "/api/providers")
	resp404.Body.Close()
	if resp404.StatusCode != 404 {
		t.Fatalf("want 404 for /api/providers, got %d", resp404.StatusCode)
	}

	// 3. /health/readiness -> 200
	respH, _ := http.Get(ts.URL + "/health/readiness")
	respH.Body.Close()
	if respH.StatusCode != 200 {
		t.Fatalf("want 200 for /health/readiness, got %d", respH.StatusCode)
	}
}

func TestKeyInfoAndClientDisconnect(t *testing.T) {
	ts, _, _ := setupTestGateway(t)

	// 1. Virtual key gets 200 with user_id
	req, _ := http.NewRequest(http.MethodGet, ts.URL+"/key/info", nil)
	req.Header.Set("Authorization", "Bearer sk-bf-staging")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		t.Fatalf("want 200 for virtual key /key/info, got %d", resp.StatusCode)
	}
	var info struct {
		Key  string `json:"key"`
		Info struct {
			UserID string   `json:"user_id"`
			Models []string `json:"models"`
		} `json:"info"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&info); err != nil {
		t.Fatal(err)
	}
	if info.Key != "vk-staging" || info.Info.UserID != "staging" || len(info.Info.Models) != 2 {
		t.Fatalf("unexpected /key/info: %+v", info)
	}

	// 2. Master key gets 404 (matches documents/identity.py contract)
	reqM, _ := http.NewRequest(http.MethodGet, ts.URL+"/key/info", nil)
	reqM.Header.Set("Authorization", "Bearer sk-master")
	respM, err := http.DefaultClient.Do(reqM)
	if err != nil {
		t.Fatal(err)
	}
	respM.Body.Close()
	if respM.StatusCode != 404 {
		t.Fatalf("want 404 for master key /key/info, got %d", respM.StatusCode)
	}

	// 3. Client disconnect immediately cancels upstream request context
	canceled := make(chan struct{}, 1)
	entered := make(chan struct{}, 1)
	slowOCR := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		entered <- struct{}{}
		<-r.Context().Done()
		canceled <- struct{}{}
	}))
	defer slowOCR.Close()
	gw, err := buildGateway("sk-master", "", slowOCR.URL, slowOCR.URL, slowOCR.URL, 10*time.Second, 10*time.Second, 10*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	slowTS := httptest.NewServer(gw)
	defer slowTS.Close()

	ctx, cancel := context.WithCancel(context.Background())
	reqC, _ := http.NewRequestWithContext(ctx, http.MethodPost, slowTS.URL+"/v1/chat/completions", bytes.NewBufferString(`{"model":"pp-ocr","messages":[]}`))
	reqC.Header.Set("Authorization", "Bearer sk-master")
	go func() {
		<-entered
		cancel()
	}()
	_, _ = http.DefaultClient.Do(reqC)
	select {
	case <-canceled:
	case <-time.After(2 * time.Second):
		t.Fatal("upstream request was not canceled on client disconnect")
	}
}

func TestHotReloadKeysAndZeroContentAccessLog(t *testing.T) {
	ocrSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id":"chat-1","choices":[{"message":{"role":"assistant","content":"OCR_SECRET_TEXT"}}]}`))
	}))
	defer ocrSrv.Close()

	dir := t.TempDir()
	keysPath := filepath.Join(dir, "keys.json")
	if err := os.WriteFile(keysPath, []byte(`[{"id":"k1","name":"alpha","value":"sk-bf-alpha","models":["pp-ocr"]}]`), 0o600); err != nil {
		t.Fatal(err)
	}
	gw, err := buildGateway("sk-master", keysPath, ocrSrv.URL, ocrSrv.URL, ocrSrv.URL, 10*time.Second, 10*time.Second, 10*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	var logBuf syncBuffer
	gw.accessLog = &logBuf
	ts := httptest.NewServer(gw)
	defer ts.Close()

	// 1. Alpha key works and logs only metadata (never content or secret)
	req, _ := http.NewRequest(http.MethodPost, ts.URL+"/v1/chat/completions", bytes.NewBufferString(`{"model":"pp-ocr","messages":[{"role":"user","content":"PII_SECRET_BODY"}]}`))
	req.Header.Set("Authorization", "Bearer sk-bf-alpha")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.Copy(io.Discard, resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 200 {
		t.Fatalf("want 200 for alpha, got %d", resp.StatusCode)
	}

	var logLine string
	for range 50 {
		if logLine = strings.TrimSpace(logBuf.String()); logLine != "" {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if strings.Contains(logLine, "PII_SECRET_BODY") || strings.Contains(logLine, "OCR_SECRET_TEXT") || strings.Contains(logLine, "sk-bf-alpha") {
		t.Fatalf("access log leaked content or secret: %s", logLine)
	}
	var entry accessLogEntry
	if err := json.Unmarshal([]byte(logLine), &entry); err != nil {
		t.Fatalf("invalid JSON access log %q: %v", logLine, err)
	}
	if entry.Method != "POST" || entry.Path != "/v1/chat/completions" || entry.Model != "pp-ocr" || entry.Key != "alpha" || entry.Status != 200 {
		t.Fatalf("unexpected access log entry: %+v", entry)
	}

	// 2. Hot-reload swaps to beta key without restart
	if err := os.WriteFile(keysPath, []byte(`[{"id":"k2","name":"beta","value":"sk-bf-beta","models":["pp-ocr"]}]`), 0o600); err != nil {
		t.Fatal(err)
	}
	if n, err := gw.reloadKeys(); err != nil || n != 2 {
		t.Fatalf("reloadKeys failed: n=%d err=%v", n, err)
	}
	reqOld, _ := http.NewRequest(http.MethodGet, ts.URL+"/v1/models", nil)
	reqOld.Header.Set("Authorization", "Bearer sk-bf-alpha")
	respOld, _ := http.DefaultClient.Do(reqOld)
	respOld.Body.Close()
	if respOld.StatusCode != 401 {
		t.Fatalf("want 401 for revoked alpha key, got %d", respOld.StatusCode)
	}
	reqNew, _ := http.NewRequest(http.MethodGet, ts.URL+"/v1/models", nil)
	reqNew.Header.Set("Authorization", "Bearer sk-bf-beta")
	respNew, _ := http.DefaultClient.Do(reqNew)
	respNew.Body.Close()
	if respNew.StatusCode != 200 {
		t.Fatalf("want 200 for new beta key, got %d", respNew.StatusCode)
	}

	// 3. Invalid JSON reload is rejected and keeps existing beta key alive
	if err := os.WriteFile(keysPath, []byte(`[{broken json`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := gw.reloadKeys(); err == nil {
		t.Fatal("expected error for broken JSON reload")
	}
	reqKeep, _ := http.NewRequest(http.MethodGet, ts.URL+"/v1/models", nil)
	reqKeep.Header.Set("Authorization", "Bearer sk-bf-beta")
	respKeep, _ := http.DefaultClient.Do(reqKeep)
	respKeep.Body.Close()
	if respKeep.StatusCode != 200 {
		t.Fatalf("want 200 (beta preserved after failed reload), got %d", respKeep.StatusCode)
	}
}
