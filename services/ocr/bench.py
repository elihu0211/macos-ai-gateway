"""Load test. Usage: bench.py <model> <images>... [-c concurrency] [-n requests]

Change the OCR_* settings, restart, run again, and keep the highest throughput with an acceptable p95.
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
    # no retries: rejected requests must show up in the result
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
    print(f"concurrency {args.concurrency}, requests {args.requests}: {dict(outcomes)}, total {wall:.1f}s")
    if latencies:
        p50, p95 = (latencies[min(len(latencies) - 1, int(len(latencies) * q))] for q in (0.5, 0.95))
        print(f"throughput {len(latencies) / wall * 60:.1f} images/min, latency p50 {p50:.2f}s, p95 {p95:.2f}s")


asyncio.run(main())
