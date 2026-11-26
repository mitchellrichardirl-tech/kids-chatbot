"""Reading a form that came with a request (ARCHITECTURE.md 7.6, "Input").

FastAPI's own form support is not used: it needs one more package, and its answer to a
bad form repeats what was sent, where 7.6 wants errors to be generic. This reader takes
an ordinary form (``application/x-www-form-urlencoded``) of at most 64 KB (7.6), in
UTF-8, with no field given twice, and answers anything else with a bare status code.
A route then asks for exactly the fields it expects with ``fields()``.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

FORM_LIMIT_BYTES = 64 * 1024
"""The limit on request bodies in 7.6."""

MOST_FIELDS = 8

TOKEN_FIELD = "csrf"  # noqa: S105 - the name of a form field (kidschat.pages.forgery)


async def form_of(request: Request) -> dict[str, str]:
    """The form that came with a request, read once; ``{}`` if the request has no body.

    Raises HTTPException 415 for a body that is not a form, 413 for one that is too
    large and 400 for one that cannot be read or gives a field twice.
    """
    if not hasattr(request.state, "form"):
        request.state.form = await _read_form(request)
    return request.state.form


def fields(form: dict[str, str], names: tuple[str, ...]) -> dict[str, str]:
    """Exactly these fields of a form; the token's field apart. HTTPException 400 if not."""
    wanted = {name: value for name, value in form.items() if name != TOKEN_FIELD}
    if set(wanted) != set(names):
        raise HTTPException(status_code=400)
    return wanted


async def _read_form(request: Request) -> dict[str, str]:
    body = b""
    try:
        async for chunk in request.stream():
            body += chunk
            if len(body) > FORM_LIMIT_BYTES:
                raise HTTPException(status_code=413)
    except ClientDisconnect:  # the browser went away mid-form: not a fault to log
        raise HTTPException(status_code=400) from None
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if not body and not kind:
        return {}
    if kind != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415)
    pairs = _parse_form(body)
    if pairs is None or len({name for name, _ in pairs}) != len(pairs):
        raise HTTPException(status_code=400)
    return dict(pairs)


def _parse_form(body: bytes) -> list[tuple[str, str]] | None:
    try:
        return parse_qsl(
            body.decode("utf-8"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=MOST_FIELDS,
            errors="strict",
        )
    except ValueError:  # includes text that is not UTF-8
        return None
