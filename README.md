# Dominion

A headless version of the card game Dominion for 2 to 4 players on a LAN.
`server.py` holds all the rules. `gui.py` is a basic window for playing, and
`client.py` is a terminal client for debugging.

Kingdom cards (2nd edition): Cellar, Market, Merchant, Militia, Mine, Moat,
Remodel, Smithy, Village, Workshop.

## Playing

On the host:

    uv run server.py --players 2

On each player's computer (use `localhost` on the host itself):

    uv run gui.py 192.168.1.20 --name Nick

Tick the cards you want and press Confirm. Confirm with nothing ticked means
"none", which ends the action or buy phase. `client.py` takes the same arguments
and shows the raw messages in a terminal instead.

`ipconfig` shows the host's IP address. Windows may ask to allow Python through
the firewall the first time. The server uses port 5000, runs one game, then exits.
If a player disconnects, the game ends for everyone. The server notices when it
next talks to that player.

If Ctrl+C does not stop the server while it is waiting, use Ctrl+Break.

## Messages

Each message is one line of JSON over TCP.

The client sends:

    {"type": "join", "name": "Nick"}
    {"type": "choice", "decision_id": 12, "choices": ["Estate"]}

The server sends:

- `welcome`: your name (changed if it was taken) and each card's cost and types
- `state`: everything you are allowed to see; other hands and all decks are counts
- `event`: something that happened, such as a play, buy, gain or discard
- `decision`: a question for you, answered with a `choice`
- `error`: your last message was not legal; the decision is then sent again
- `game_over`: the reason, winners and scores

Every question has the same shape:

    {"type": "decision", "id": 12, "player": "Nick", "action": "discard",
     "source": "Cellar", "options": ["Copper", "Estate"], "min": 0, "max": 2}

Choose between `min` and `max` cards from `options`. An empty list means "none",
which is also how you end the action or buy phase. A card listed twice in
`options` can be chosen twice.

## Debug log

    uv run server.py --players 2 --debug

This writes `logs/game-<date-time>.log` and prints the same lines:

    3673 09:13:32 turn 88 Nick TRASH Smithy

That is the line number, time, turn, player, action and details. The log has every
message (`SENT`, `RECEIVED`), refused choices (`REJECTED`), and after each turn every
player's `HAND`, `DECK` and `DISCARD PILE`. `CARD CHECK FAILED` means a card was lost
or duplicated. The log shows hidden cards, so don't share it during a game.

To see only the game's actions, in PowerShell:

    Select-String -NotMatch " SENT | RECEIVED " logs\game-....log

The `SEED` line near the top can be reused to repeat the same shuffles, as long as
the players join in the same order and make the same choices:

    uv run server.py --players 2 --debug --seed 123

## Tests

    uv run -m unittest
