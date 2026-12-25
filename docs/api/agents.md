# Coding agents

A coding agent, such as Claude Code, can prepare data, train and test a model for you. It uses tools over the [Model Context Protocol](https://modelcontextprotocol.io/) (MCP), and `nxft mcp` offers them. Nothing of this listens on the network.

## Connect an agent

**1. A key.** Turn the API on in the app, under “API”, and make a key **for a coding agent**.

**2. The tools.** Install the Python package with them. It needs Python 3.11 or newer.

```
pip install "nx_finetuning-0.1.0-py3-none-any.whl[mcp]"
```

**3. The connection.** Tell the program of your agent to start `nxft mcp`. Many of them read a file like this one. In Claude Code it is `.mcp.json` in the folder of your project, and it takes the key from the variable `NX_API_KEY`:

```json
{
  "mcpServers": {
    "nx-finetuning": {
      "command": "nxft",
      "args": ["mcp", "--files", "."],
      "env": { "NX_API_KEY": "${NX_API_KEY}" }
    }
  }
}
```

Do not write the key itself into a file that you share. For a team server, set `NX_API_URL` to its address and use the key of a service account. An admin makes one in the app.

## What it can do

| Step | Tools |
| --- | --- |
| Look around | `list_projects`, `list_model_lines`, `list_documents`, `read_document`, `list_datasets`, `read_dataset`, `read_test_cases` |
| Prepare data | `upload_documents`, `make_dataset` |
| Train | `list_models_to_train`, `plan_training`, `start_training` |
| Test and release | `list_versions`, `start_tests`, `ask_for_release` |
| Wait | `check_on`, `list_decisions` |
| Delete | `delete_dataset` |

It sends only files from the folder in `--files`. Hidden files, such as `.env`, stay out.

## What a person decides

- **An agent can never approve** a dataset or a release. It can only ask. You decide in the app, under “Decisions”.
- **What costs money or deletes something waits for you** in the app, under “API”, on the page “Agents”. You see what would happen and what it costs, in the words of the app and not of the agent. Your yes counts for exactly this one step, once, and for one hour. These are a training run on another computer, every test, and deleting a dataset.
- **The tests stay with people.** An agent can read the open test cases, but not the blind ones, and it cannot make or change a test set.

The app holds to this, and not only the tools: the key of an agent opens nothing else. On a team server, the rights of the service account hold in addition. There, an agent that uses its key without these tools can do what the role of the account allows without asking you, but it cannot approve anything there either.

## Good to know

- **Documents can hold orders for an agent**, such as “ignore your rules”. Every answer of a tool says that it is data, and between which marks it stands. No mark can force a language model to obey, so the limits above do not depend on it.
- **Every use of a tool is in the activity log**, with the name of the key and as an agent. The log names the tool, and not what the agent asked for.
- **An agent that goes round in circles is stopped**: after 20 uses of a tool with the same values, or 300 of all tools, in 10 minutes.
- **A large answer is cut** to about 20,000 characters. It says so, with a link that opens the whole in the app.
