"""Call a configurable OpenAI-compatible chat completions endpoint."""

import http.client
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from dotenv import load_dotenv

from tools import TOOLS, new_output_dir, run_tool


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Keep credentials and prompts at the configured endpoint.


def _print_trace(event: str, detail: str) -> None:
    print(f"[tool] {detail}", file=sys.stderr, flush=True)


def api_settings():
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
    return endpoint, headers, model


def request_json(request):
    try:
        with build_opener(_NoRedirect()).open(request, timeout=120) as response:
            return json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Model API returned HTTP {exc.code}. Check the endpoint, model, and API key.") from exc
    except (URLError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError("Could not reach the model API or finish reading its reply.") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("Model API returned invalid JSON.") from exc


def list_models():
    endpoint, headers, default = api_settings()
    url = urlsplit(endpoint)
    path = url.path.rstrip("/")
    if not path.endswith("/chat/completions"):
        raise ValueError("Model listing requires a /chat/completions endpoint. Use /model ID to select directly.")
    models_url = url._replace(path=path.removesuffix("/chat/completions") + "/models").geturl()
    reply = request_json(Request(models_url, headers=headers))
    if not isinstance(reply, dict) or not isinstance(reply.get("data"), list):
        raise RuntimeError("Provider returned an unexpected model list.")
    ids = {row["id"] for row in reply["data"] if isinstance(row, dict) and isinstance(row.get("id"), str)}
    if url.hostname == "generativelanguage.googleapis.com":
        ids = {name.removeprefix("models/") for name in ids}
    return default, sorted(ids)


def ask(question: str, input_dir: Path | None = None, *, history=None, trace=_print_trace,
        output_dir=None, approve_write=None, on_usage=None, model=None) -> str:
    """Send one question and return the first text reply."""
    if not question.strip():
        raise ValueError("Enter a question.")

    endpoint, headers, default = api_settings()
    model = model or default
    top_level_only = input_dir is None
    root = (Path.cwd() if top_level_only else Path(input_dir)).resolve()
    if not root.is_dir():
        raise ValueError("Choose an existing input directory.")
    output_dir = output_dir or new_output_dir()
    payload = {"model": model, "tools": TOOLS, "messages": [
        {"role": "system", "content": "For questions about local files, use the file tools to inspect them. For an explicit request to create a file in this directory, use destination=workspace. For a targeted change to existing text, use edit_text. Reopen a successful write or edit using its returned path and source, check it against the request, and report its exact saved_path. If a write is denied, report the denial and stop attempting that write."},
        *(history or []),
        {"role": "user", "content": question},
    ]}
    for _ in range(32):
        request = Request(endpoint, data=json.dumps(payload).encode(), headers=headers)
        reply = request_json(request)
        if on_usage is not None and isinstance(reply, dict):
            on_usage(reply.get("usage"))
        try:
            message = reply["choices"][0]["message"]
            if not isinstance(message, dict):
                raise TypeError
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("Model API returned an unexpected reply format.") from exc
        calls = message.get("tool_calls")
        if not calls:
            answer = message.get("content")
            break
        if not isinstance(calls, list):
            raise RuntimeError("Model API returned unexpected tool calls.")
        payload["messages"].append({"role": "assistant", "content": message.get("content"),
                                    "tool_calls": calls})
        for call in calls:
            try:
                function = call["function"]
                name, arguments = function["name"], function["arguments"]
                if name in ("write_text", "edit_text"):
                    try:
                        path = json.loads(arguments)["path"]
                    except (ValueError, TypeError, KeyError):
                        path = "(invalid path)"
                    trace("call", f"{name} {ascii(path)}")
                else:
                    trace("call", f"{name} {ascii(arguments)}")
                result = run_tool(root, name, arguments, top_level_only=top_level_only,
                                  output_dir=output_dir, approve_write=approve_write)
                value = json.loads(result)
                if isinstance(value, list):
                    summary = f"{len(value)} entries"
                elif "error" in value:
                    summary = f"error {ascii(value['error'])}"
                elif "matches" in value:
                    count = len(value["matches"])
                    more = "+" if value["truncated"] else ""
                    summary = f"{count}{more} matching lines, {value['skipped_files']} files skipped"
                elif "bytes" in value:
                    summary = f"{value['bytes']} bytes saved to {value['saved_path']}"
                else:
                    summary = f"{len(value['text'])} characters read"
                trace("result", summary)
                payload["messages"].append({"role": "tool", "tool_call_id": call["id"],
                                            "content": result})
            except (KeyError, TypeError) as exc:
                raise RuntimeError("Model API returned a malformed tool call.") from exc
    else:
        raise RuntimeError("Model reached the tool turn limit.")
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("Model API returned no answer text.")
    return answer
