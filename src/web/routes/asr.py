"""
src/web/routes_asr.py - ASR 语音上传解析、格式白名单过滤与纠错流端点
"""

import logging
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from flask import Blueprint, jsonify, request
from werkzeug.utils import secure_filename
import yaml

import src.web.state as state
from src.asr.asr_normalizer import normalize_terminology
from src.asr.asr_service import ASRInputError, ASRUnavailableError
from .translate import _translate_text_internal
from src.web.state import CONFIG_DIR, _require_api_token

logger = logging.getLogger(__name__)

asr_bp = Blueprint("asr", __name__)

_ASR_API_KEYS = ("language", "direct_to_llm", "allowed_extensions", "max_upload_mb")


def _load_asr_api_config() -> dict:
    """Read API settings from the flat config, with ``api`` overrides."""
    cfg_path = CONFIG_DIR / "asr.yaml"
    if not cfg_path.exists():
        return {}
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            return {}
        config = {key: data[key] for key in _ASR_API_KEYS if key in data}
        api = data.get("api")
        if isinstance(api, dict):
            config.update({key: api[key] for key in _ASR_API_KEYS if key in api})
        return config
    except Exception as exc:
        logger.warning("Failed to load asr.yaml configuration: %s", exc)
    return {}


def _config_bool(config: dict, key: str, default: bool) -> bool:
    val = config.get(key, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return bool(val)


_asr_api_config = _load_asr_api_config()
_asr_direct_to_llm = _config_bool(_asr_api_config, "direct_to_llm", True)
_allowed_audio_extensions = {
    str(ext).lower().lstrip(".")
    for ext in _asr_api_config.get("allowed_extensions", ["wav", "mp3", "flac", "m4a", "ogg", "webm"])
}


def _is_allowed_audio(filename: str) -> bool:
    suffix = Path(filename).suffix.lower().lstrip(".")
    return bool(suffix and suffix in _allowed_audio_extensions)


@asr_bp.route("/api/asr", methods=["POST"])
@_require_api_token
def api_asr():
    req_id = f"req_{uuid.uuid4().hex[:8]}"
    if state._shared_asr is None:
        return jsonify({
            "ok": False,
            "code": 503,
            "error": "service_unavailable",
            "msg": "ASR service is not initialized",
            "request_id": req_id,
            "retryable": True
        }), 503

    audio = request.files.get("audio")
    if audio is None or not audio.filename:
        return jsonify({
            "ok": False,
            "code": 400,
            "error": "missing_file",
            "msg": "missing audio file (expected form field: 'audio')",
            "request_id": req_id,
            "retryable": False
        }), 400

    original_filename = audio.filename
    sanitized_filename = secure_filename(original_filename)
    filename = sanitized_filename
    # Non-ASCII stems can disappear during sanitization (录音.wav -> wav).
    # Check the original extension, then store under a generated safe basename.
    suffix = Path(original_filename).suffix.lower()
    if _is_allowed_audio(original_filename):
        filename = f"audio_{uuid.uuid4().hex}{suffix}"
    content_length = request.content_length
    audit_ip = request.remote_addr or "UNKNOWN"
    audit_ua = (request.headers.get('User-Agent') or '')[:200]
    audit_ts = datetime.now(timezone.utc).isoformat()
    audit_size = content_length if content_length is not None else -1
    logger.info(
        "[SECURITY_ASR_AUDIT] sanitization orig_filename=%r safe_filename=%r size_bytes=%s remote_ip=%s user_agent=%r utc_time=%s request_id=%s",
        original_filename, filename, audit_size, audit_ip, audit_ua, audit_ts, req_id,
    )
    if sanitized_filename != original_filename:
        logger.warning(
            "[SECURITY_ASR_SANITIZED] Using a safe upload filename. orig=%r safe=%r ip=%s ua=%r time=%s request_id=%s",
            original_filename, filename, audit_ip, audit_ua[:100], audit_ts, req_id,
        )
    if not _is_allowed_audio(original_filename):
        return jsonify({
            "ok": False,
            "code": 400,
            "error": "unsupported_format",
            "msg": f"unsupported audio format: {suffix}",
            "allowed_extensions": sorted(_allowed_audio_extensions),
            "request_id": req_id,
            "retryable": False
        }), 400

    language = (request.form.get("language") or _asr_api_config.get("language") or "Chinese").strip()
    translate_to_chinese = request.form.get("translate_to_chinese", "true").strip().lower() != "false"

    try:
        with tempfile.TemporaryDirectory(prefix="seagent_asr_") as tmpdir:
            audio_path = Path(tmpdir) / filename
            audio.save(audio_path)
            result = state._shared_asr.transcribe_file(audio_path, language=language)

            raw_text = result["text"]
            if language.lower() == "english" and translate_to_chinese and raw_text.strip():
                try:
                    translated_text = _translate_text_internal(raw_text, "Chinese")
                except Exception as translate_err:
                    logging.error(f"Failed to translate English ASR to Chinese: {translate_err}")
                    translated_text = raw_text
            else:
                translated_text = raw_text

            normalization = normalize_terminology(translated_text)

        return jsonify({
            "code": 200,
            "text": result["text"],
            "corrected_text": normalization["corrected_text"],
            "normalization_changed": normalization["normalization_changed"] or (translated_text != raw_text),
            "replacements": normalization["replacements"],
            "warnings": normalization["warnings"],
            "transcript": result["text"],
            "direct_to_llm": _asr_direct_to_llm,
            "language_hint": result["language_hint"],
            "device": result["device"],
            "elapsed_ms": result["elapsed_ms"],
            "segments": result["segments"],
        })
    except ASRInputError as e:
        logger.info("Invalid ASR audio upload: %s request_id=%s", e, req_id)
        err_msg = str(e)
        if language.lower() == "english":
            en_input_errors = {
                "音频文件为空，请重新录音或上传有效音频。": "The audio file is empty. Please record again or upload a valid audio file.",
                "无法解码音频，请重新录音或上传有效音频。": "Unable to decode the audio file. Please record again or upload a valid audio file.",
                "音频中没有有效采样，请重新录音或上传有效音频。": "No valid audio samples were found. Please record again or upload a valid audio file.",
            }
            err_msg = en_input_errors.get(err_msg, err_msg)
        return jsonify({
            "ok": False,
            "code": 422,
            "error": "invalid_audio",
            "msg": err_msg,
            "request_id": req_id,
            "retryable": False
        }), 422
    except ASRUnavailableError as e:
        logging.error("ASR service unavailable: %s", e)
        return jsonify({
            "ok": False,
            "code": 503,
            "error": "service_unavailable",
            "msg": (
                "Speech recognition service is currently unavailable. Please try again later."
                if language.lower() == "english"
                else "语音识别服务当前不可用，请稍后重试。"
            ),
            "request_id": req_id,
            "retryable": True
        }), 503
    except Exception as e:
        logging.error(f"ASR processing exception: {e}", exc_info=True)
        return jsonify({
            "ok": False,
            "code": 500,
            "error": "ASRProcessingError",
            "msg": (
                "Speech recognition processing error. Please try again later."
                if language.lower() == "english"
                else "语音识别服务异常，请稍后重试。"
            ),
            "request_id": req_id,
            "retryable": True
        }), 500
