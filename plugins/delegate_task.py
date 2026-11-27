# plugins/delegate_task.py
from logging_config import get_logger

logger = get_logger(name="DelegateTask")

PLUGIN_METADATA = {
    "name": "Delegate Task",
    "description": "Spawns a sub-agent with a specific persona (Researcher, CodeGen, QA, Auditor) to execute tasks independently",
    "version": "2.0.0",
    "tags": ["agents", "sub-agent", "delegation", "parallel", "crewai"],
    "author": "KokertechAI",
    "requires": [],
    "permissions": ['ai']
}

COMMAND_NAME = "DELEGATE_TASK"
SCHEMA = {
    "action": "DELEGATE_TASK",
    "task": "<detailed instructions for the sub-agent>",
    "persona": "<Researcher|CodeGen|QA|Auditor>",
    "mode": "<agent|crew>"
}

# SCHEMA advertises CodeGen/QA, but sub_agents only knows Coder/Auditor —
# map the advertised aliases so SubAgent() never raises "Unknown persona".
_PERSONA_ALIASES = {"codegen": "Coder", "qa": "Auditor"}


def _resolve_persona(persona):
    name = str(persona or "Researcher").strip() or "Researcher"
    return _PERSONA_ALIASES.get(name.lower(), name)


def execute(intent_json):
    task = intent_json.get("task")
    persona = _resolve_persona(intent_json.get("persona", "Researcher"))
    mode = intent_json.get("mode", "agent")
    
    if not task:
        return "❌ ERROR: Missing 'task' parameter."
    
    # Crew mode: use CrewAI orchestration with all agents
    if mode == "crew":
        try:
            from crew_integration import run_crew_team
            result = run_crew_team(task, process="sequential")
            return f"Crew Task Complete:\n\n{str(result).strip()}"
        except Exception as e:  # noqa: BLE001 — crew delegation failure returned to caller
            logger.warning(f"Crew delegation failed: {e}", exc_info=True)
            return f"❌ Crew delegation failed: {e}"
    
    # Agent mode: use single SubAgent (original behavior)
    try:
        from sub_agents import SubAgent
        agent = SubAgent(persona=persona)
        result = str(agent.execute(task, timeout=120) or "").strip()
        # SubAgent.execute reports failures as "Error: ..." / "Failed: ..." strings;
        # don't dress them up as a completed task.
        if result.startswith(("Error:", "Failed:")):
            return f"❌ Sub-Agent [{persona}] failed: {result}"
        return f"Sub-Agent [{persona}] Task Complete:\n\n{result}"
    except Exception as e:  # noqa: BLE001 — sub-agent delegation failure returned to caller
        logger.warning(f"Sub-agent delegation failed ({persona}): {e}", exc_info=True)
        return f"❌ Sub-Agent delegation failed: {str(e)}"