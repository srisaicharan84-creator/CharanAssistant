"""
extras.py - plugs all of Charan's advanced features into ui_bar.py with one import.

    import extras
    extras.init(orb)                        # once, after the UI exists
    reply = extras.try_fast_path(text, orb) # offline commands
    extras.TOOLS                            # Gemini tool functions
    extras.memory_block()                   # extra system-prompt text (remembered facts)
"""
import briefings
import file_intel
import memory_store
import phone_link
import stt_engine
import web_lookup
import workflows

TOOLS = [
    memory_store.remember_fact,
    memory_store.recall_facts,
    memory_store.forget_fact,
    briefings.morning_briefing,
    briefings.weather_summary,
    briefings.get_current_context,
    workflows.run_workflow,
    workflows.create_workflow,
    workflows.list_workflows,
    workflows.delete_workflow,
    file_intel.search_my_files,
    file_intel.rebuild_file_index,
    web_lookup.web_lookup,
    web_lookup.fetch_page_text,
]


# The ONLY tools Gemini may use when a command comes from the phone (read-only / harmless).
SAFE_TOOLS = [
    memory_store.recall_facts,
    briefings.morning_briefing,
    briefings.weather_summary,
    briefings.get_current_context,
    workflows.list_workflows,
    file_intel.search_my_files,
    web_lookup.web_lookup,
    web_lookup.fetch_page_text,
]


def memory_block() -> str:
    try:
        return memory_store.prompt_block()
    except Exception:
        return ""


def try_fast_path(prompt: str, orb=None):
    for mod in (memory_store, briefings, workflows, file_intel):
        try:
            reply = mod.try_fast_path(prompt)
        except Exception as e:
            reply = f"Sorry, that feature hit an error: {type(e).__name__}"
        if reply:
            return reply
    return None


def init(orb):
    """Starts background services. Every part is optional and fails safely."""
    log = getattr(orb, "_log_voice", print)
    try:
        workflows.set_runner(orb._workflow_step)
    except Exception:
        pass
    try:
        stt_engine.preload(log=log)
    except Exception:
        pass
    try:
        briefings.start_monitor(lambda text, speak: orb._notify(text, speak))
    except Exception:
        pass
    try:
        file_intel.start_background_index()
    except Exception:
        pass
    try:
        phone_link.start(orb._phone_command, screenshot_fn=orb._phone_screenshot, status_fn=orb._phone_status, log=log)
    except Exception:
        pass
