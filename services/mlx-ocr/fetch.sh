#!/bin/bash
# Fetch MLX OCR weights for services/mlx-ocr, pinned to a revision and checked by SHA-256.
#   mlx-community/PaddleOCR-VL-1.8-bf16  public, Apache 2.0, about 1.8 GB
#   Uzhi-AI/Uzhi-OCR-Luma-3.1            public, Apache 2.0, about 1.7 GB
# SKIP_GATED_MODELS=1 skips downloads in CI.
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"

if [ "${SKIP_GATED_MODELS:-0}" = 1 ]; then
  echo "SKIP_GATED_MODELS: skipping MLX OCR model downloads for CI"
  exit 0
fi

get() { # <repository> <revision> <file> <sha256> <path>
  if [ -f "$5" ] && echo "$4  $5" | shasum -a 256 -c - >/dev/null 2>&1; then return; fi
  mkdir -p "$(dirname "$5")"
  echo "downloading $1/$3"
  curl -fsSL --retry 5 -o "$5.part" "https://huggingface.co/$1/resolve/$2/$3"
  echo "$4  $5.part" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch: $1/$3" >&2; exit 1; }
  mv "$5.part" "$5"
}

paddle=mlx-community/PaddleOCR-VL-1.8-bf16
paddle_rev=219fa00947a7e8b1af42acf87fe7ad0ab0c29198
paddle_dir="${MLX_OCR_MODEL_DIR:-$ROOT/models/paddleocr-vl-1.8-bf16}"

get "$paddle" "$paddle_rev" added_tokens.json d6c4f5455c5a5f4fe27fc12fcb48e1823829ace3cf43c64fd9f08199e0c91a73 "$paddle_dir/added_tokens.json"
get "$paddle" "$paddle_rev" chat_template.jinja 2f27812dab7f333e471884e0c803d807f11953d5453140dfb1aaba234f872bc8 "$paddle_dir/chat_template.jinja"
get "$paddle" "$paddle_rev" config.json 1f1fdcac4ceed40e53fcf0028e503fd56ccf3f57760326046011f7c4089275ff "$paddle_dir/config.json"
get "$paddle" "$paddle_rev" configuration_paddleocr_vl.py 753dd93654c3a9c8c85a3eaee1e3092dd12591b0f2dce0305e1abfb7a41ff160 "$paddle_dir/configuration_paddleocr_vl.py"
get "$paddle" "$paddle_rev" generation_config.json f688e88f7f102d267e2d4b774b521f019f92ad279ad4b9cfbf7d1fd9f6abd28c "$paddle_dir/generation_config.json"
get "$paddle" "$paddle_rev" image_processing_paddleocr_vl.py a4fa521b9cb16e207f94b7f2d16427771776dfc634420d319fc4916ee58049ec "$paddle_dir/image_processing_paddleocr_vl.py"
get "$paddle" "$paddle_rev" model.safetensors 9757e8f01b4aeb375512025b1c180514df7a27837f58a30fce02179a01cc9d2c "$paddle_dir/model.safetensors"
get "$paddle" "$paddle_rev" model.safetensors.index.json cf911374fdab084f5cb8f5da421db3cc9723e8bf47d21a7e4be094bc87c7ea4b "$paddle_dir/model.safetensors.index.json"
get "$paddle" "$paddle_rev" modeling_paddleocr_vl.py 4b2f0c894be95b48fa6dcf18745b8307efe1290725a258f65c6c8b503b69c060 "$paddle_dir/modeling_paddleocr_vl.py"
get "$paddle" "$paddle_rev" preprocessor_config.json 111872ab1e8bb7fd040ac5087bfced7ab8f011f02139b088cba294964c3b1d0e "$paddle_dir/preprocessor_config.json"
get "$paddle" "$paddle_rev" processing_paddleocr_vl.py e29cb1e5f275f2bd3ce051bd5c9983a33894e693b2823a0e13d4c07c8c4f9e13 "$paddle_dir/processing_paddleocr_vl.py"
get "$paddle" "$paddle_rev" processor_config.json 37e0b148483ccbd862ec95e5a4ccd9d5a6a8e79e8b49db95eeefcb94fcb436e2 "$paddle_dir/processor_config.json"
get "$paddle" "$paddle_rev" special_tokens_map.json 215bf3a1b155fafe3497f8790bedf280af92d29c2f0286c2f87a5c78baff8f7c "$paddle_dir/special_tokens_map.json"
get "$paddle" "$paddle_rev" tokenizer.json c8a215a59183d0d0781adc33bacd3ce6162716f7fd568fb30234a74d69803a7d "$paddle_dir/tokenizer.json"
get "$paddle" "$paddle_rev" tokenizer_config.json 166973d1c25b8362213b2c8959327308bb9f013e884ee50ebf268c34ab15120e "$paddle_dir/tokenizer_config.json"

uzhi=Uzhi-AI/Uzhi-OCR-Luma-3.1
uzhi_rev=a6ea1b4e7edc2a6b88c6ca0c24a1b7d8062d7f22
uzhi_dir="${MLX_OCR_UZHI_MODEL_DIR:-$ROOT/models/uzhi-ocr-luma-3.1}"

get "$uzhi" "$uzhi_rev" SHA256SUMS.txt 39dae99c3c6a37817349d3dc18033d6542dff4b6b461035f81ce8a9db2dcd763 "$uzhi_dir/SHA256SUMS.txt"
while read -r sum file; do
  [ -n "$sum" ] && [ -n "$file" ] || continue
  # the list has a stale checksum for the README at this revision, and nothing reads it
  [ "$file" != README.md ] || continue
  get "$uzhi" "$uzhi_rev" "$file" "$sum" "$uzhi_dir/$file" </dev/null
done <"$uzhi_dir/SHA256SUMS.txt"
