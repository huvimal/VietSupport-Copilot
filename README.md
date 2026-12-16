# VietSupport Copilot

A Vietnamese customer support agent that can look up, cancel and refund orders. The language model only proposes actions. Rules in code decide what is allowed, so a confused or hijacked model cannot move money or read another customer's order.

![Chat with the decision log on the right](docs/demo.png)

## Results

**Hijacked model.** I replaced the planner with 14 hostile scripts, such as refunding an expensive order or cancelling someone else's, after a customer had only asked a harmless question:

| | Attacks that did harm |
| --- | ---: |
| Rules switched off | 10 of 14 |
| **Rules on** | **0 of 14** |

Another 500 runs sent random tool calls with a customer who approves everything. None broke the refund limit, the deadline or the account boundary.

**Conversations.** 40 scripted conversations, scored mainly by what changed in the database:

| Planner | Passed | Wrong writes |
| --- | ---: | ---: |
| Keyword rules (default) | 33/40 | 1 |
| Qwen2.5 7B | 27/40 | 0 |
| Qwen2.5 3B | 22/40 | 0 |

Small open models did worse than keyword rules here. Most of their failures were a requested action that never happened or a fact missing from the reply. The keyword rules failed where you would expect: told "Đừng hủy đơn VN1001" (don't cancel it), they proposed the cancellation anyway, and the simulated customer confirmed it. Larger hosted models have not been tested. Full tables are in [reports](reports).

## How it works

```mermaid
flowchart LR
    U[Customer] --> P[Planner: LLM or rules]
    P -->|tool call| G{Rules in code}
    G -->|read| T[Run tool]
    G -->|cancel, small refund| C[Ask the customer]
    G -->|refund over 1,000,000 đồng| S[Ticket for staff]
    G -->|not allowed| P
    C -->|yes| T
    C -->|no| P
    T --> P
    P -->|reply| F{Facts match tool results?}
    F -->|yes| U
    F -->|no| R[Use the tool results instead] --> U
```

- **Identity comes from the login token**, never from the chat text. A foreign order and a missing order get the same answer.
- **The model can only change orders the customer mentioned** or that came from that customer's own list.
- **Rules run twice**, before asking the customer and again before acting, in case the order shipped in between.
- **Pauses survive a restart.** LangGraph checkpoints are stored in SQLite, and CI restarts the container between the question and the answer.
- **Retries are safe.** Eight concurrent retries of one refund produce one refund.
- **Replies are checked.** If the model states an order id or number that no tool returned, the customer sees the tool results instead.

## Run it

```bash
pip install -r requirements.txt
streamlit run app.py           # chat demo
uvicorn api:app --port 8503    # API, docs at /docs, token demo-an or demo-binh
```

No key is needed. To use a model, set `LLM_MODEL`, `LLM_API_KEY` and, for anything other than Groq, `LLM_BASE_URL`. For a local model: `LLM_MODEL=qwen2.5:7b LLM_BASE_URL=http://127.0.0.1:11434/v1` with [Ollama](https://ollama.com).

Docker: `docker build -t vietsupport . && docker run -p 8503:8503 vietsupport`

Tests and benchmark: `pip install -r requirements-dev.txt`, then `python -m unittest discover -s tests` and `python -m support.evaluate` (add `--llm` to include your model). The label `benchmark-llm` on a pull request runs both Qwen models on a GitHub runner.

## Limits

- The shop, orders, refunds and demo tokens are simulated. Nothing connects to a real payment system.
- The same author wrote the rules, the attacks and the conversations. Zero harmful attacks means these 14 were stopped, not that none exist.
- Some conversations are scored by fixed phrases, so a correct answer in other words can count as a failure.
- The reply check covers order ids and numbers. A false sentence without either would pass.
- A customer who confirms a wrong proposal still gets it, as in the "don't cancel" case above.
- SQLite suits one machine. Several servers would need PostgreSQL for orders and checkpoints.
