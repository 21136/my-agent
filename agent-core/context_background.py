"""Speculative summaries: worker computes only, session owner validates and commits."""
from concurrent.futures import Future
from copy import copy, deepcopy
from dataclasses import dataclass
from threading import BoundedSemaphore, Event, Thread

import context as ctx
from llm_client import LLMClient, LLMCancelledError

_slots = BoundedSemaphore(2)


@dataclass
class _Job:
    future: Future
    cancel: Event
    client: object
    key: tuple
    prefix: list
    start: int
    end: int


def _key(s, model, cfg):
    m = s.meta
    return (s.conversation_id, s.session_dir, s.paths.agent_root, m.active_shell,
            m.project_id, m.project_root, s.goal, m.llm_model, tuple(m.topics), model,
            cfg, m.compact_before_index, ctx.effective_compact_start(s), ctx.load_active_digest(s))


def status(s):
    job = getattr(s, '_summary_job', None)
    if not job:
        return getattr(s, '_summary_status', '')
    if job.cancel.is_set():
        return '已取消'
    if not job.future.done():
        return '后台摘要中'
    return '生成失败，保留原文' if job.future.exception() or not job.future.result()[0] else '摘要待校验'


def cancel(s):
    job = getattr(s, '_summary_job', None)
    if job:
        job.cancel.set()
        if not job.future.done():
            try:
                job.client.cancel_current_request()
            except Exception:
                pass  # The foreground request must still receive its cancel signal.


def eligible(s, llm):
    return (type(llm) is LLMClient and 'chat' not in vars(llm)
            and s.meta.active_shell in ('grow', 'project') and not s.paths._fixed_code_root
            and s._messages_fully_loaded and not s._messages_corrupt and not s._messages_unpersisted)


def schedule(s, llm, model, *, client_factory=None):
    """Called only by the serialized turn owner after a pressure check."""
    if getattr(s, '_summary_job', None):
        return True
    if client_factory is None and not eligible(s, llm):
        return False
    cfg = ctx.load_context_config()
    start = ctx.effective_compact_start(s)
    end = ctx.compute_compact_split_index(s.messages, start, keep_turns=cfg.keep_turns)
    if not end or end <= start or not _slots.acquire(blocking=False):
        return False
    try:
        snap = copy(s)
        snap.meta = deepcopy(s.meta)
        snap.messages = deepcopy(s.messages[start:end])
        client = client_factory() if client_factory else LLMClient(config=deepcopy(llm.config), paths=llm.paths)
        job = _Job(Future(), Event(), client, _key(s, model, cfg), snap.messages, start, end)
        client.set_cancel_event(job.cancel)

        def run():
            try:
                value = ctx.summarize_messages_for_digest(
                    snap, snap.messages, client, config=cfg, prior_digest=job.key[-1])
                job.future.set_result(value)
            except Exception as exc:
                job.future.set_exception(exc)
            finally:
                _slots.release()

        s._summary_job = job
        Thread(target=run, name='context-summary', daemon=True).start()
        return True
    except Exception:
        s._summary_job = None
        s._summary_status = '后台摘要未启动'
        _slots.release()
        return False


def poll(s, model, *, hard, stop):
    job = getattr(s, '_summary_job', None)
    if not job:
        return None
    while not job.future.done():
        if not hard:
            return None
        if stop.wait(.1):
            cancel(s)
            raise LLMCancelledError('compaction cancelled')
    s._summary_job = None
    cfg = ctx.load_context_config()
    end = job.end
    if (job.cancel.is_set() or stop.is_set() or job.key != _key(s, model, cfg)
            or s.messages[job.start:end] != job.prefix or not s._messages_fully_loaded
            or s._messages_corrupt or s._messages_unpersisted):
        s._summary_status = '旧摘要已丢弃'
        return None
    if job.future.exception() or not job.future.result()[0]:
        s._summary_status = '生成失败，保留原文'
        return None
    body, mechanical = job.future.result()
    s._summary_status = '校验未通过，保留原文'
    result = ctx._commit_compaction(s, cfg, end, job.prefix, body, mechanical)
    if result.compacted:
        s._summary_status = '后台摘要已应用'
    return result
