#!/bin/bash
# Model files this service needs, pinned to a revision and checked by hash.
#   PP-OCRv6 medium             public, Apache 2.0, about 140 MB
#   orientation, layout, table  public, Apache 2.0, about 145 MB
#   SikaDeer-Flash-OCR (int8)   gated, Apache 2.0, about 130 MB: needs a Hugging Face token with access
#   SikaDeer-OCR (full)         gated, Apache 2.0, about 2.3 GB: the same token, with access to this model too
# Every one of them is part of the service: without one of them this script, and with it setup.sh, fails.
# SKIP_GATED_MODELS=1 leaves the two gated ones out. It is for CI, which holds no token.
# FETCH_TRAINING=1 also fetches the FP32 Flash weights (380 MB) that trainer_ctc.py needs.
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"
python="$ROOT/services/ocr/.venv/bin/python"
[ -x "$python" ] || die "not installed, run scripts/setup.sh first"

# the folders the service will read, from the same settings: settings.env, OCR_CONFIG, ocr_config.yaml
folder_of() { PYTHONPATH="$ROOT/lib" "$python" services/ocr/src/config.py "$1"; }
target="$(folder_of ppocr)"

get() { # <repository> <revision> <file> <sha256> <path>
  if [ -f "$5" ] && echo "$4  $5" | shasum -a 256 -c - >/dev/null 2>&1; then return; fi
  mkdir -p "$(dirname "$5")"
  echo "downloading $1/$3"
  curl -fsSL --retry 5 -o "$5.part" "https://huggingface.co/$1/resolve/$2/$3"
  echo "$4  $5.part" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch: $1/$3" >&2; exit 1; }
  mv "$5.part" "$5"
}

det=PaddlePaddle/PP-OCRv6_medium_det_onnx
det_rev=61323801669c338b7891481ec7bac61ce31b576a
rec=PaddlePaddle/PP-OCRv6_medium_rec_onnx
rec_rev=50c7eacafc52fa7bcf4194e8cd08e46f8558504b

get "$det" "$det_rev" inference.onnx eb13b44b25bb36f89528b68720af8a61d9cf381176107f465db1757b65d086e1 "$target/det/inference.onnx"
get "$det" "$det_rev" inference.yml 7298d5ead546584af2504d03355f881ac7a7bc0eb1e282d3e159277c1d0af871 "$target/det/inference.yml"
get "$rec" "$rec_rev" inference.onnx 9c09abf0957f7968c7586464b7397b84ad2387a0497a351af40e9acc71b673ba "$target/rec/inference.onnx"
get "$rec" "$rec_rev" inference.yml 991b700facf5b50a7de193468207d5f4255b538dde0d312ae3b7c7a9b6873129 "$target/rec/inference.yml"

orientation="$(folder_of orientation)"
structure="$(folder_of structure)"
doc=PaddlePaddle/PP-LCNet_x1_0_doc_ori_onnx
doc_rev=7330ab7039123e46af2dc03154b9969aa412c61d
get "$doc" "$doc_rev" inference.onnx af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92 "$orientation/inference.onnx"
layout=PaddlePaddle/PP-DocLayoutV3_onnx
layout_rev=46bbdf188bb0a772c08aed74882ce7e51a8f1ea6
get "$layout" "$layout_rev" inference.onnx 45bf71750b00739a41fc209f132eb104a4d6b5bb29483c9078164d8b87cf28ba "$structure/layout/inference.onnx"
get "$layout" "$layout_rev" inference.yml 506fcfac13b3b546ae40d7886b44126420f392adb694e3f8bb6a6286a1f90fdc "$structure/layout/inference.yml"
table=PaddlePaddle/SLANet_plus_onnx
table_rev=7dbe640e127602bf506815e822c09758de73c482
get "$table" "$table_rev" inference.onnx 7790c0c13ce064782c9d22ebeb16b4da8216f83d3ba576da962c106ef58386da "$structure/table/inference.onnx"
get "$table" "$table_rev" inference.yml 8a6372d3269a6f112fe13a2da7952a84da6e112c10a3146cbb43de5bd01d19fa "$structure/table/inference.yml"

[ "${SKIP_GATED_MODELS:-0}" != 1 ] || { echo "SKIP_GATED_MODELS: without the SikaDeer models, for CI only"; exit 0; }

# The SikaDeer models are behind a form on Hugging Face (approved automatically). The token is read from HF_TOKEN or
# the Keychain and passed on standard input, so that it does not appear in the process list. It is only needed for
# files that are not there yet.
flash=OpenFormosa/sikadeer-flash-ocr
flash_rev=9db17377839b84ff9596e4393d5e6bb357c16335
flash_folder="$(folder_of sikadeer)"
full=OpenFormosa/sikadeer-ocr
full_rev=e6c04dcb17a9a38ddc8fbdcb53152b5087dc5012
full_folder="$(folder_of sikadeer_full)"
token="${HF_TOKEN:-$(security find-generic-password -a "$USER" -s HF_TOKEN -w 2>/dev/null || true)}"

no_access() { # <repository>
  cat >&2 <<MSG
$1 was not downloaded, and the OCR service needs it. Ask for access at
https://huggingface.co/$1, then store a read token and run this again:
  security add-generic-password -a "\$USER" -s HF_TOKEN -U -w
MSG
  exit 1
}

gated() { # <repository> <revision> <file> <sha256> <folder>
  if [ -f "$5/$3" ] && echo "$4  $5/$3" | shasum -a 256 -c - >/dev/null 2>&1; then return; fi
  [ -n "$token" ] || no_access "$1"
  mkdir -p "$(dirname "$5/$3")"
  echo "downloading $1/$3"
  printf 'Authorization: Bearer %s' "$token" |
    curl -fsSL --retry 5 -H @- -o "$5/$3.part" "https://huggingface.co/$1/resolve/$2/$3" || no_access "$1"
  echo "$4  $5/$3.part" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch: $1/$3" >&2; exit 1; }
  mv "$5/$3.part" "$5/$3"
}

gated "$flash" "$flash_rev" charset.json e3a9045f034e8485c93ba5a8b59cbd6ad2a9a810911f5e129ed512b9e8d751a8 "$flash_folder"
gated "$flash" "$flash_rev" config.json 505f9647559fd59022e2aa0cd23e7f4a9c333cf49e44b58925fb00ea9bb5ac17 "$flash_folder"
gated "$flash" "$flash_rev" onnx/flash.int8.onnx 145af5f643f90cc9e91659a3bc690a1a36e261f9383903a7f976e2ca9f1e0930 "$flash_folder"
[ "${FETCH_TRAINING:-0}" != 1 ] ||
  gated "$flash" "$flash_rev" model.safetensors b0659aca66806c76a15d95dfd595dcccfec1a8a75da0ba007f2f4830b634cf28 "$flash_folder"

# The full model brings Python that runs when it is loaded (barbet/), so its own list of hashes is pinned here and every
# file on the list is checked against it.
gated "$full" "$full_rev" SHA256SUMS 21741284c84fda83400aaf49eef933f43881de57e5732115296a1a288c35462c "$full_folder"
while read -r sum file; do
  gated "$full" "$full_rev" "$file" "$sum" "$full_folder" </dev/null
done <"$full_folder/SHA256SUMS"
