"""Quota-aware Gemini model selection and failover."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future
import time
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from yt_tier1_engine.usage import track_request
from yt_tier1_engine.job_control import checkpoint

try:
    from httpx import TimeoutException
except ImportError:
    from httpx2 import TimeoutException

REQUEST_SECONDS = 180

MAX_RATE_LIMIT_RETRIES = 3
MAX_UNAVAILABLE_RETRIES = 1


class SearchUnavailable(RuntimeError):
    """No Search endpoint is available. Use the direct-source pipeline."""


GATEWAY_ONLY = "storyfoundry-gateway-only"


def gemini_client(api_key: str):
    if api_key == GATEWAY_ONLY:
        from .cloud_gateway import Gateway
        return Gateway()
    # Only this module should retry, so each attempt gets a quota reservation.
    return genai.Client(api_key=api_key, http_options={
        "timeout": REQUEST_SECONDS * 1000, "retry_options": {"attempts": 1},
    })


def _bounded_request(client, model, contents, config):
    # A socket timeout alone doesn't bound a slow stream. Only the caller can
    # commit usage, save a response or move the pipeline to its next stage.
    future = Future()

    def send():
        try:
            future.set_result(client.models.generate_content(
                model=model, contents=contents, config=config,
            ))
        except Exception as error:
            future.set_exception(error)

    deadline = time.monotonic() + REQUEST_SECONDS
    threading.Thread(target=send, daemon=True, name="gemini-request").start()
    while True:
        checkpoint(waiting=True)
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("Gemini request deadline exceeded")
        try:
            return future.result(timeout=min(left, 0.5))
        except TimeoutError:
            if future.done():
                return future.result()


def configured_model_chain(value: Any, *, task: str) -> tuple[str, ...]:
    if isinstance(value, str):
        configured = [value]
    elif isinstance(value, list):
        configured = value
    else:
        raise ValueError(
            f"models.{task} must be a model name or a non-empty list of model names."
        )

    chain: list[str] = []
    for model in configured:
        if not isinstance(model, str) or not model.strip():
            raise ValueError(
                f"models.{task} must contain only non-empty model names."
            )
        normalized = model.strip()
        if normalized not in chain:
            chain.append(normalized)
    if not chain:
        raise ValueError(f"models.{task} must contain at least one model name.")
    return tuple(chain)


def generate_content_with_fallback(
    client: Any,
    *,
    model_chain: tuple[str, ...],
    contents: str,
    config: types.GenerateContentConfig,
    task: str,
    database_path: str | Path | None = None,
    video_id: int | None = None,
    single_attempt: bool = False,
) -> tuple[Any, str]:
    logger = logging.getLogger(__name__)
    from . import team
    search = task == "grounded research" and bool(getattr(config, "tools", None))
    online = getattr(client, "online_preparation", False) is True
    if search and online:
        raise SearchUnavailable("Online preparation uses the direct-source pipeline.")
    multiple = len(model_chain) > 1
    if not single_attempt or multiple:
        model_chain = team.ready_models(model_chain, search=search)
        if search and not model_chain:
            raise SearchUnavailable("Search is cooling down after previous failures.")
    for model_index, model in enumerate(model_chain):
        endpoint = ("search", model) if search else model
        for retry_index in range(MAX_RATE_LIMIT_RETRIES + 1):
            checkpoint(model=model, task=task, model_number=model_index + 1,
                       model_count=1 if single_attempt else len(model_chain),
                       attempt=retry_index + 1, timeout_seconds=REQUEST_SECONDS)
            try:
                with track_request(
                    database_path, model=model, task=task, video_id=video_id,
                    retry=retry_index > 0, fallback=model_index > 0 and retry_index == 0,
                ) as result:
                    response = _bounded_request(client, model, contents, config)
                    result["response"] = response
                team.record_availability(endpoint, True)
                return response, model
            except (TimeoutError, TimeoutException) as error:
                team.record_availability(endpoint, False)
                if single_attempt or model_index + 1 == len(model_chain):
                    if search:
                        raise SearchUnavailable("Search timed out.") from error
                    raise RuntimeError(
                        f"Gemini timed out during {task} on {model}. Resume to retry saved work."
                    ) from error
                logger.warning("Gemini timed out on %s during %s. Trying next model.", model, task)
                break
            except genai.errors.APIError as error:
                if (error.code in (408, 504) or (online and error.code == 524)
                        or error.status == "DEADLINE_EXCEEDED"):
                    team.record_availability(endpoint, False)
                    if not single_attempt and model_index + 1 < len(model_chain):
                        break
                    if search:
                        raise SearchUnavailable("Search timed out.") from error
                    raise RuntimeError(f"Gemini timed out during {task}. Resume to retry.") from error
                quota_error = error.code == 429 or error.status == "RESOURCE_EXHAUSTED"
                unavailable_error = error.code in (500, 502, 503) or error.status == "UNAVAILABLE"
                if not quota_error and not unavailable_error:
                    raise
                team.record_availability(endpoint, False)
                if single_attempt:
                    raise
                retry_limit = (
                    MAX_RATE_LIMIT_RETRIES if quota_error else MAX_UNAVAILABLE_RETRIES
                )
                # Don't spend four identical requests per model on a shared
                # Search quota. A single configured model still gets a retry.
                if quota_error and search:
                    retry_limit = 0 if len(model_chain) > 1 else 1
                # A scoring outage may have left just one healthy endpoint.
                # Try each remaining model first, then allow one bounded retry
                # for a transient service failure on the last hosted model.
                if online:
                    last_model = model_index + 1 == len(model_chain)
                    retry_limit = MAX_UNAVAILABLE_RETRIES if last_model and not quota_error else 0
                elif team.supervised() and multiple:
                    retry_limit = 0
                if retry_index < retry_limit:
                    delay = 5 if online else 2**retry_index
                    logger.warning(
                        "Gemini model %s is temporarily unavailable for %s; retrying in %s "
                        "seconds (retry %s/%s).",
                        model,
                        task,
                        delay,
                        retry_index + 1,
                        retry_limit,
                    )
                    time.sleep(delay)
                    continue
                if model_index + 1 < len(model_chain):
                    next_model = model_chain[model_index + 1]
                    if retry_limit == 0:
                        time.sleep(1)
                    logger.warning(
                        "Gemini model %s failed with %s; switching %s to %s.",
                        model,
                        error.status or error.code,
                        task,
                        next_model,
                    )
                    break
                if search and error.code in (500, 502):
                    raise SearchUnavailable("Search service unavailable.") from error
                raise
            finally:
                checkpoint(waiting=True, clear_request=True)
    raise RuntimeError(f"No Gemini model was available for {task}.")
