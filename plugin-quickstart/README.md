# quickstart

One screen to a working agent: paste a model key, type your phone number, done.

```
hermes quickstart                      # three prompts, hidden key input
hermes quickstart --dry-run            # check the key, write nothing
hermes quickstart --non-interactive --key ... --phone +91...
```

## What it does

1. Names the free options before asking for anything, with the link for each.
2. Takes the key (hidden input), works out which provider it belongs to from its shape, and
   **checks it with one real call** before saving anything. A rejected key, a rate limit, an
   account with no credit and an offline box each get their own sentence.
3. Picks a model from the provider's own model list, so nothing is hardcoded and nothing goes
   stale.
4. Takes the phone number, checks it looks like a full number with a country code.
5. Writes the key to `~/.hermes/.env` through Hermes's own secure writer, the model through
   the same path `hermes model` uses, and the owner to
   `~/.hermes/plugin-data/quickstart/owner.json` (mode 0600).
6. Prints the three next steps, including the pairing message to send from that number.

## What it does not do

- It does not create an account anywhere, on any service.
- It does not ask for a card, and it does not need one: the free options are the first thing
  printed and the flow works end to end on a free key.
- It does not write config by hand: if Hermes's own helpers are missing, it stops and says so
  rather than producing a config the agent cannot read.
- It does not claim a provider Hermes does not know: an unsupported provider id is refused
  before anything is saved, with the supported list and the `hermes model -> custom` route.

## Providers

| Provider | Key shape | Free? |
|---|---|---|
| NVIDIA NIM | `nvapi-` | free API key, no card needed (listed first: it is the key the owner already has) |
| OpenRouter | `sk-or-` | free models, no card needed |
| Hugging Face | `hf_` | free monthly credits, no card needed |
| Anthropic | `sk-ant-` | paid, card required |
| OpenAI | `sk-` / `sk-proj-` | paid, card required |

Google AI Studio and Groq are recognised by key shape but are not offered: see below.

Google AI Studio and Groq keys are recognised but not offered: Hermes has no built-in provider
id for them here, so quickstart refuses them rather than writing a model that would not
resolve. Add them with `hermes model -> custom`.

The list is filtered at runtime against the providers this Hermes actually knows, so a
provider that moves out of core disappears from the list instead of breaking the setup.

## Tests

`tests/plugins/test_quickstart_plugin.py`: key shapes, phone validation, probe success and
both failure shapes, model preference, free-option filtering, the dry run writing nothing, and
the non-interactive guards.
