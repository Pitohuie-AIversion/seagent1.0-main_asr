"""Faults shared by disposable server and tests. Never installed by the application."""
from functools import wraps


def install(web, inject):
    def wrap(owner, name, location):
        original = getattr(owner, name)

        @wraps(original)
        def call(*args, **kw):
            if location in ("snapshot", "persist") and inject(location):
                raise web.draft_journal.StorageFailure("injected") if location == "persist" else OSError("injected")
            value = original(*args, **kw)
            if location == "process" and inject(location):
                raise RuntimeError("injected after processing")
            if location == "persist" and inject("ack"):
                raise web.draft_journal.StorageFailure("lost checkpoint acknowledgement")
            return value

        setattr(owner, name, call)
        return original

    return [(owner, name, wrap(owner, name, loc)) for owner, name, loc in (
        (web.DialogueManager, "process", "process"),
        (web.DialogueManager, "export_snapshot", "snapshot"),
        (web.draft_journal, "persist", "persist"),
    )]


def cold(web, sid):
    with web._sessions_lock:
        web._sessions_manager.pop(sid, None)
        web._chat_turns = web.ChatTurns()


def instrument(web):
    from flask import g, has_request_context, request

    def inject(name):
        if has_request_context() and request.headers.get("X-Recovery-Test") == name:
            if name == "snapshot" and not getattr(g, "processed", False):
                return False
            g.injected_recovery = name
            return True
        return False

    install(web, inject)
    database = web.draft_journal.database
    persist = web.draft_journal.persist

    @wraps(database)
    def checked_database():
        if has_request_context() and getattr(g, "offline", False):
            raise web.draft_journal.StorageFailure("verification offline")
        return database()

    @wraps(persist)
    def interrupted(*args, **kwargs):
        if has_request_context() and (inject("unknown_before") or inject("unknown_after")):
            if g.injected_recovery == "unknown_after":
                persist(*args, **kwargs)
            g.offline = True
            raise web.draft_journal.StorageFailure("ack unavailable")
        return persist(*args, **kwargs)

    web.draft_journal.database = checked_database
    web.draft_journal.persist = interrupted
    original = web.DialogueManager.process

    @wraps(original)
    def process(*args, **kwargs):
        result = original(*args, **kwargs)
        g.processed = True
        return result

    web.DialogueManager.process = process

    @web.app.before_request
    def clear_cache():
        if request.headers.get("X-Recovery-Test") == "cold":
            cold(web, request.args["session_id"])
            g.injected_recovery = "cold"

    @web.app.after_request
    def observed(response):
        response.headers["X-Recovery-Injected"] = getattr(g, "injected_recovery", "")
        return response
