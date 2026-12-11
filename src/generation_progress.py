"""Persisted real CAD generation boundaries; no timing-based progress."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from threading import Lock
from typing import Any

from desktop.runtime_paths import atomic_write_text, read_text_with_retry

_PROGRESS: ContextVar[Path | None] = ContextVar('cad_generation_progress', default=None)
_LAST_PAYLOADS: dict[Path, dict[str, Any]] = {}
_LAST_PAYLOADS_LOCK = Lock()
_MAX_CACHED_PAYLOADS = 64

FILENAME = 'generation_progress.json'
MESSAGES = {
    'queued': '等待前一个任务完成',
    'preparing': '正在读取机台与磨前参数',
    'outline': '导轨外形已重建',
    'cavity': '真实型腔、六处避空和侧视已重建',
    'dimensions': '尺寸已绑定真实几何',
    'candidate': '正在生成正式候选图',
    'preview': '正在生成预览',
    'validation': '正在校验几何与尺寸',
    'promotion': '正在晋级通过校验的图纸',
    'dwg_export': '正在转换并校验 AutoCAD 2007 DWG',
    'complete': '图纸已通过校验并输出',
}


@contextmanager
def progress_context(task_dir: Path):
    token = _PROGRESS.set(task_dir / FILENAME)
    try:
        yield
    finally:
        _PROGRESS.reset(token)


def progress_path() -> Path | None:
    current = _PROGRESS.get()
    if current is not None:
        return current
    configured = os.getenv('CAD_GENERATION_PROGRESS_FILE')
    return Path(configured) if configured else None


def read_progress(task_dir: Path) -> dict[str, Any] | None:
    target = task_dir / FILENAME
    try:
        payload = json.loads(read_text_with_retry(target))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False))
    resolved = path.resolve(strict=False)
    with _LAST_PAYLOADS_LOCK:
        if len(_LAST_PAYLOADS) >= _MAX_CACHED_PAYLOADS and resolved not in _LAST_PAYLOADS:
            _LAST_PAYLOADS.pop(next(iter(_LAST_PAYLOADS)))
        _LAST_PAYLOADS[resolved] = copy.deepcopy(payload)


def _load_payload_for_emit(path: Path) -> dict[str, Any]:
    existing = read_progress(path.parent)
    if existing is not None:
        existing.setdefault('events', [])
        return existing
    if path.exists():
        resolved = path.resolve(strict=False)
        with _LAST_PAYLOADS_LOCK:
            cached = _LAST_PAYLOADS.get(resolved)
            if cached is not None:
                return copy.deepcopy(cached)
    return {
        'task_id': path.parent.name,
        'events': [],
        'scene': None,
        'result': None,
        'error': None,
    }


def emit(
    stage: str,
    *,
    scene: dict | None = None,
    error: str | None = None,
    result: dict | None = None,
    complete: bool = False,
) -> None:
    path = progress_path()
    if path is None:
        return
    payload = _load_payload_for_emit(path)
    now = datetime.now(timezone.utc).isoformat()
    events = payload['events']
    has_error = error is not None
    if events and events[-1]['status'] == 'running' and (has_error or events[-1]['stage'] != stage):
        events[-1]['status'] = 'failed' if has_error else 'completed'
    if has_error:
        error_text = error if error != '' else '生成任务失败。'
        message = error_text
        if not events:
            events.append({'stage': stage, 'status': 'failed', 'at': now, 'message': message})
        elif events[-1]['status'] != 'failed':
            events[-1]['status'] = 'failed'
    else:
        error_text = None
        message = MESSAGES.get(stage, stage)
        if not (events and events[-1]['stage'] == stage):
            events.append({
                'stage': stage,
                'status': 'completed' if complete else 'running',
                'at': now,
                'message': message,
            })
    payload.update(
        stage=stage,
        status='failed' if has_error else ('passed' if complete else 'running'),
        message=message,
        error=error_text,
        events=events[-40:],
    )
    if scene is not None:
        payload['scene'] = scene
    if result is not None:
        payload['result'] = result
    _write(path, payload)


def fail(message: str, *, result: dict | None = None) -> None:
    path = progress_path()
    payload = read_progress(path.parent) if path else None
    if payload is None and path is not None and path.exists():
        resolved = path.resolve(strict=False)
        with _LAST_PAYLOADS_LOCK:
            payload = _LAST_PAYLOADS.get(resolved)
    stage = payload.get('stage', 'preparing') if payload else 'preparing'
    emit(stage, error='' if message is None else str(message), result=result)


def geometry_ready(filename: Path | Any, machine: Any) -> None:
    if progress_path() is None:
        return
    from . import drawing_scene

    scene_from_doc = getattr(drawing_scene, 'scene_from_document', None)
    if hasattr(filename, 'modelspace') and callable(scene_from_doc):
        scene = scene_from_doc(filename, machine, source='debug_dxf')
    else:
        scene = drawing_scene.scene_from_dxf(filename, machine, source='debug_dxf')
    for stage, groups in [
        ('outline', {'outline', 'center'}),
        ('cavity', {'outline', 'center', 'cavity'}),
        ('dimensions', {'outline', 'center', 'cavity', 'dimensions'}),
    ]:
        partial = {
            **scene,
            'views': [
                {**view, 'primitives': [p for p in view['primitives'] if p['group'] in groups]}
                for view in scene['views']
            ],
        }
        emit(stage, scene=partial)
