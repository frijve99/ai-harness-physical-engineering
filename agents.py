"""Call a configurable OpenAI-compatible chat completions endpoint."""

import http.client
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dotenv import load_dotenv


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Keep credentials and prompts at the configured endpoint.


def ask(question: str) -> str:
    """Send one question and return the first text reply."""
    if not question.strip():
        raise ValueError("Enter a question.")

    load_dotenv(Path(__file__).with_name(".env"))
    endpoint = os.getenv("HARNESS_API_URL", "").strip()
    model = os.getenv("HARNESS_MODEL", "").strip()
    if not endpoint or not model:
        raise ValueError("Set HARNESS_API_URL and HARNESS_MODEL before running.")
    url = urlsplit(endpoint)
    local_http = url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
    if not url.hostname or not (url.scheme == "https" or local_http):
        raise ValueError("Use an HTTPS endpoint or a local HTTP endpoint.")

    headers = {"Content-Type": "application/json"}
    key = os.getenv("HARNESS_API_KEY")
    if url.hostname == "generativelanguage.googleapis.com":
        key = os.getenv("GEMINI_API_KEY") or key
        if not key:
            raise ValueError("Set GEMINI_API_KEY in .env before calling Gemini.")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {"model": model, "messages": [{"role": "user", "content": question}]}
    request = Request(endpoint, data=json.dumps(payload).encode(), headers=headers)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=120) as response:
            reply = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Model API returned HTTP {exc.code}. Check the endpoint, model, and API key.") from exc
    except (URLError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError("Could not reach the model API or finish reading its reply.") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("Model API returned invalid JSON.") from exc
    try:
        answer = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("Model API returned an unexpected reply format.") from exc
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("Model API returned no answer text.")
    return answer
