"""併發壓測：python bench.py <模型> <影像>... [-c 併發數] [-n 請求數]

在部署機上改 OCR_WORKERS 重啟後各跑一次，挑吞吐最高、p95 可接受的值。
"""
import argparse
import asyncio
import base64
import collections
import mimetypes
import os
import time

from openai import APIStatusError, AsyncOpenAI

parser = argparse.ArgumentParser()
parser.add_argument("model")
parser.add_argument("images", nargs="+")
parser.add_argument("-c", "--concurrency", type=int, default=4)
parser.add_argument("-n", "--requests", type=int, default=20)


def data_uri(path):
    with open(path, "rb") as file:
        mime = mimetypes.guess_type(path)[0] or "image/png"
        return f"data:{mime};base64," + base64.b64encode(file.read()).decode()


async def main():
    args = parser.parse_args()
    # 不重送：被退回的請求要如實算在結果裡
    client = AsyncOpenAI(
        base_url=os.environ.get("OCR_BASE_URL", "http://127.0.0.1:4000/v1"),
        api_key=os.environ["OCR_API_KEY"],
        max_retries=0,
        timeout=600,
    )
    urls = [data_uri(path) for path in args.images]
    gate = asyncio.Semaphore(args.concurrency)
    latencies, outcomes = [], collections.Counter()

    async def one(i):
        async with gate:
            started = time.perf_counter()
            try:
                await client.chat.completions.create(
                    model=args.model,
                    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": urls[i % len(urls)]}}]}],
                )
                latencies.append(time.perf_counter() - started)
                outcomes["ok"] += 1
            except APIStatusError as error:
                outcomes[str(error.status_code)] += 1

    started = time.perf_counter()
    await asyncio.gather(*(one(i) for i in range(args.requests)))
    wall = time.perf_counter() - started
    latencies.sort()
    print(f"併發 {args.concurrency}，請求 {args.requests}：{dict(outcomes)}，總時間 {wall:.1f}s")
    if latencies:
        p50, p95 = (latencies[min(len(latencies) - 1, int(len(latencies) * q))] for q in (0.5, 0.95))
        print(f"吞吐 {len(latencies) / wall * 60:.1f} 張/分，延遲 p50 {p50:.1f}s、p95 {p95:.1f}s")


asyncio.run(main())
