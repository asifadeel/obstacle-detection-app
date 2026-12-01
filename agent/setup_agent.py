"""One-time setup: creates (or updates) the agent, its environment and a memory store.

Run it once, and again whenever you change the system prompt or tools in config.py:

    python agent/setup_agent.py            # web tools off, sandbox network limited
    python agent/setup_agent.py --web      # web search/fetch on, sandbox network unrestricted

IDs are saved to agent/state.json; the bot reads them from there.
"""

import argparse

import anthropic

from config import AGENT_NAME, MODEL, SYSTEM_PROMPT, load_state, save_state


def build_tools(web: bool) -> list:
    return [
        {
            "type": "agent_toolset_20260401",
            # "auto": safe calls run on their own, risky ones pause and the bot asks you on Telegram.
            "default_config": {"enabled": True, "permission_policy": {"type": "auto"}},
            "configs": [
                {"name": "web_search", "enabled": web},
                {"name": "web_fetch", "enabled": web},
            ],
        }
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--web",
        action="store_true",
        help="Enable web search/fetch. This also gives the agent's sandbox unrestricted internet access.",
    )
    args = parser.parse_args()

    client = anthropic.Anthropic()
    state = load_state()

    # Environment: where the agent's tools (bash, files, code) run. A new one is created when the
    # networking choice changes, because web tools only reach the open web with unrestricted networking.
    networking = (
        {"type": "unrestricted"}
        if args.web
        else {"type": "limited", "allow_package_managers": True, "allow_mcp_servers": True}
    )
    if state.get("environment_id") is None or state.get("web") != args.web:
        env = client.beta.environments.create(
            name=f"study-assistant-{'web' if args.web else 'offline'}",
            config={"type": "cloud", "networking": networking},
        )
        state["environment_id"] = env.id
        state["web"] = args.web
        state["sessions"] = {}  # old sessions point at the old environment
        print(f"Created environment {env.id}")

    # Memory store: persists notes, tasks and preferences across conversations.
    if state.get("memory_store_id") is None:
        store = client.beta.memory_stores.create(
            name="student-memory",
            description=(
                "The student's long-term notes: tasks and deadlines, course list, study "
                "preferences, and facts they asked you to remember. Keep files small and organised."
            ),
        )
        state["memory_store_id"] = store.id
        print(f"Created memory store {store.id}")

    tools = build_tools(args.web)
    if state.get("agent_id") is None:
        agent = client.beta.agents.create(
            name=AGENT_NAME, model=MODEL, system=SYSTEM_PROMPT, tools=tools
        )
        print(f"Created agent {agent.id} (version {agent.version})")
    else:
        current = client.beta.agents.retrieve(state["agent_id"])
        agent = client.beta.agents.update(
            state["agent_id"],
            version=current.version,
            model=MODEL,
            system=SYSTEM_PROMPT,
            tools=tools,
        )
        print(f"Updated agent {agent.id} (now version {agent.version})")
    state["agent_id"] = agent.id

    save_state(state)
    print("Saved IDs to agent/state.json. Start the bot with: python agent/bot.py")


if __name__ == "__main__":
    main()
