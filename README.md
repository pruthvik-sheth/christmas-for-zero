# Christmas for $0

Turn forgotten gift cards into Christmas presents.

You add your gift cards to a web app. Grok Bot finds real gifts that suit your family, works out the cheapest mix and fills the carts. You approve every payment yourself. The AI never sees a card number.

Built at Santa's Agenthon (1Password x Grok Bot), December 12, 2026.

> **This is a demo.** The gift cards are made up and the payments are simulated. Don't enter a real card.

## How it works

| Part | What it does |
|---|---|
| **Grok Bot** | Shops on real store websites and stops at the cart |
| **MCP server** (`server.py`, port 8000) | Gives Grok Bot three tools, protected by a bearer token |
| **Web app** (`webapp.py`, port 8001) | Where you add cards and approve payments. It opens only on your own computer |
| **1Password** | Stores the card numbers and PINs in a vault, and the bearer token in an Environment |

### The tools

- `list_cards`: the store, website, balance and expiry of each card, and nothing else.
- `best_split`: checks every combination of gift options and returns the one that costs you the least.
- `pay_with_card`: asks for a simulated payment, then waits for you to approve it.

## How it keeps cards safe

- **The bot can't approve its own payments.** There's no approve tool. Approval needs a click in the web app, which runs on a separate port that isn't shared and refuses requests that come through a proxy or tunnel.
- **Every reply is checked.** If a reply contains a card number, PIN or token, the server blocks it. Log lines are checked too.
- **"Card numbers seen by AI" is measured.** A separate check scans the data actually sent to the bot and counts any secret it finds.
- **Card numbers go to the 1Password CLI through standard input,** never on a command line.
- **Every payment request and its outcome is written to an audit log** (`audit.jsonl`), without card numbers.

### What it doesn't protect against

- The web app knows a click came from your computer, not who made it. Software that controls your browser could click Approve.
- Balances are typed in by hand and aren't checked with the store.
- Balances and activity reset when the server restarts.

## Run it

You need Python 3.10 or newer, the [1Password app and CLI](https://www.1password.dev/cli), and **Integrate with 1Password CLI** turned on in the app under Settings, Developer.

1. Install the packages. These commands are for Windows PowerShell:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Create a vault for the cards:

   ```powershell
   op vault create "Christmas Gift Cards"
   ```

3. In 1Password, create an Environment with one variable, `MCP_BEARER_TOKEN`. Use at least 32 random letters and numbers.

4. Start the server with that Environment's ID:

   ```powershell
   op run --environment <environment-id> -- .\.venv\Scripts\python.exe server.py
   ```

5. Open http://127.0.0.1:8001 and add a gift card.

### Connect Grok Bot

Grok Bot needs to reach port 8000. If it's on your Tailscale network, share that port there, and only that port:

```powershell
tailscale serve --bg --http=80 8000
```

Before you start the server, set `PUBLIC_HOST` to your computer's Tailscale name so the server accepts it:

```powershell
$env:PUBLIC_HOST = "<computer>.<tailnet>.ts.net"
```

Then add a custom connector in Grok Bot with the URL `http://<computer>.<tailnet>.ts.net/mcp` and the header `Authorization: Bearer <token>`.

**Never share port 8001.** That's where you approve payments.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The tests use made-up values and don't need 1Password. They plant leaks on purpose to prove they get blocked, and check that the bot can't approve a payment, spend a card twice or reach the web app.
