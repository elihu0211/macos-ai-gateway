"""Client of the OCR interface of macos-ai-gateway."""
from aigw_client.ocr import (Char, GatewayError, InvalidResponse, Line, OcrClient, RateLimited, Reading, Region,
                             Rejected, Unauthorized, Unavailable, Untrusted)

__all__ = ["Char", "GatewayError", "InvalidResponse", "Line", "OcrClient", "RateLimited", "Reading", "Region",
           "Rejected", "Unauthorized", "Unavailable", "Untrusted"]
