"""Headless Dominion server: all of the game's rules live in this file.

The file reads top to bottom in four parts:
  1. DebugLog          - the audit log written by --debug
  2. Cards             - one short function per card, then the CARDS table
  3. Player and Game   - the game state and the rules that change it
  4. Networking        - sending and receiving JSON, joining, and starting up

The server does one thing at a time: it asks one player a question, waits for
the answer, applies it, and moves on.
"""

import argparse
import json
import random
import socket
import sys
import traceback
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PORT = 5000


# ---------------------------------------------------------------------------
# 1. Debug log
# ---------------------------------------------------------------------------


class DebugLog:
    """Writes numbered lines to a file and the terminal, or nothing if folder is None."""

    def __init__(self, folder=None):
        self.file = None
        self.line_number = 0
        self.turn = 0  # Game updates this so every line shows its turn
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"game-{datetime.now():%Y-%m-%d-%H%M%S}.log"
            self.file = path.open("w", encoding="utf-8")
            print(f"Writing debug log to {path}")

    def write(self, name, action, detail=""):
        if self.file is None:
            return
        self.line_number += 1
        time = datetime.now().strftime("%H:%M:%S")
        line = f"{self.line_number:04} {time} turn {self.turn} {name} {action} {detail}"
        print(line)
        # flush so the last lines are on disk even if the server crashes
        print(line, file=self.file, flush=True)

    def close(self):
        if self.file is not None:
            self.file.close()


# ---------------------------------------------------------------------------
# 2. Cards
#
# Each function does what the card says. By the time it runs, the card has
# already been moved from the player's hand to the table.
# ---------------------------------------------------------------------------


def play_copper(game, player):
    player.coins += 1


def play_silver(game, player):
    # Merchants played earlier this turn pay out on the first Silver only.
    player.coins += 2 + player.merchant_bonus
    player.merchant_bonus = 0


def play_gold(game, player):
    player.coins += 3


def play_cellar(game, player):
    player.actions += 1
    cards = game.ask(player, "discard", "Cellar", player.hand, 0, len(player.hand))
    game.discard(player, cards)
    game.draw_cards(player, len(cards))


def play_market(game, player):
    game.draw_cards(player, 1)
    player.actions += 1
    player.buys += 1
    player.coins += 1


def play_merchant(game, player):
    game.draw_cards(player, 1)
    player.actions += 1
    player.merchant_bonus += 1


def play_militia(game, player):
    # Opponents may reveal a Moat before the attack does anything at all.
    victims = [
        opponent
        for opponent in game.opponents_of(player)
        if not game.reveals_moat(opponent, "Militia")
    ]
    player.coins += 2
    for victim in victims:
        extra = len(victim.hand) - 3
        if extra > 0:
            cards = game.ask(victim, "discard", "Militia", victim.hand, extra, extra)
            game.discard(victim, cards)


def play_mine(game, player):
    treasures = cards_of_type(player.hand, "Treasure")
    for card in game.ask(player, "trash", "Mine", treasures, 0, 1):
        game.trash(player, card)
        options = cards_of_type(game.cards_up_to(CARDS[card].cost + 3), "Treasure")
        for gained in game.ask(player, "gain", "Mine", options, 1, 1):
            game.gain(player, gained, to_hand=True)


def play_moat(game, player):
    # The "reveal to block an attack" half of Moat is Game.reveals_moat.
    game.draw_cards(player, 2)


def play_remodel(game, player):
    for card in game.ask(player, "trash", "Remodel", player.hand, 1, 1):
        game.trash(player, card)
        options = game.cards_up_to(CARDS[card].cost + 2)
        for gained in game.ask(player, "gain", "Remodel", options, 1, 1):
            game.gain(player, gained)


def play_smithy(game, player):
    game.draw_cards(player, 3)


def play_village(game, player):
    game.draw_cards(player, 1)
    player.actions += 2


def play_workshop(game, player):
    for gained in game.ask(player, "gain", "Workshop", game.cards_up_to(4), 1, 1):
        game.gain(player, gained)


@dataclass
class Card:
    cost: int
    types: list[str]
    play: Callable | None = None  # Victory cards and Curses cannot be played
    points: int = 0


CARDS = {
    "Copper": Card(0, ["Treasure"], play_copper),
    "Silver": Card(3, ["Treasure"], play_silver),
    "Gold": Card(6, ["Treasure"], play_gold),
    "Estate": Card(2, ["Victory"], points=1),
    "Duchy": Card(5, ["Victory"], points=3),
    "Province": Card(8, ["Victory"], points=6),
    "Curse": Card(0, ["Curse"], points=-1),
    "Cellar": Card(2, ["Action"], play_cellar),
    "Market": Card(5, ["Action"], play_market),
    "Merchant": Card(3, ["Action"], play_merchant),
    "Militia": Card(4, ["Action", "Attack"], play_militia),
    "Mine": Card(5, ["Action"], play_mine),
    "Moat": Card(2, ["Action", "Reaction"], play_moat),
    "Remodel": Card(4, ["Action"], play_remodel),
    "Smithy": Card(4, ["Action"], play_smithy),
    "Village": Card(3, ["Action"], play_village),
    "Workshop": Card(3, ["Action"], play_workshop),
}


def cards_of_type(cards, card_type):
    return [card for card in cards if card_type in CARDS[card].types]


def make_supply(player_count):
    """Return {card name: number in the pile} for the start of a game."""
    # Every action card in CARDS is a kingdom card with a pile of 10.
    supply = {card: 10 for card in cards_of_type(CARDS, "Action")}
    # The players' 7 starting Coppers come out of the pile of 60. Their
    # starting Estates do not come out of the Estate pile.
    supply["Copper"] = 60 - 7 * player_count
    supply["Silver"] = 40
    supply["Gold"] = 30
    for card in cards_of_type(CARDS, "Victory"):
        supply[card] = 8 if player_count == 2 else 12
    supply["Curse"] = 10 * (player_count - 1)
    return supply


# ---------------------------------------------------------------------------
# 3. Player and Game
# ---------------------------------------------------------------------------


class Player:
    def __init__(self, name, connection):
        self.name = name
        self.connection = connection
        # Cards are just their names. The top of the deck is deck[0], and the
        # top of the discard pile is discard_pile[-1].
        self.deck = []
        self.hand = []
        self.in_play = []
        self.discard_pile = ["Copper"] * 7 + ["Estate"] * 3
        self.turns_taken = 0
        self.start_turn()

    def start_turn(self):
        self.actions = 1
        self.buys = 1
        self.coins = 0
        self.merchant_bonus = 0

    def all_cards(self):
        return self.deck + self.hand + self.in_play + self.discard_pile

    def points(self):
        return sum(CARDS[card].points for card in self.all_cards())


class Game:
    def __init__(self, players, log, seed=None):
        if seed is None:
            seed = random.randrange(1_000_000)
        self.random = random.Random(seed)
        self.players = players
        self.log = log
        self.supply = make_supply(len(players))
        self.trash_pile = []
        self.current_player = players[0]
        self.phase = "setup"
        self.turn_number = 0
        self.decision_id = 0
        self.starting_cards = self.count_all_cards()
        self.log.write("server", "SEED", seed)

    # --- Running the game ---

    def play(self):
        """Play a whole game and send everyone the result."""
        self.random.shuffle(self.players)  # random turn order
        self.log.write("server", "ORDER", ", ".join(p.name for p in self.players))
        for player in self.players:
            self.draw_cards(player, 5)  # the empty deck makes this shuffle first
        self.log_all_cards()

        while True:
            for player in self.players:
                self.take_turn(player)
                if self.is_over():
                    self.send_result()
                    return

    def take_turn(self, player):
        self.turn_number += 1
        self.log.turn = self.turn_number
        self.current_player = player
        player.turns_taken += 1
        player.start_turn()
        self.announce(player, "start turn")

        self.action_phase(player)
        self.buy_phase(player)
        self.cleanup_phase(player)

        self.log_all_cards()
        self.check_no_cards_lost()

    def action_phase(self, player):
        self.phase = "action"
        while player.actions > 0:
            options = cards_of_type(player.hand, "Action")
            cards = self.ask(player, "play action", "action phase", options, 0, 1)
            if not cards:
                return
            player.actions -= 1
            self.play_card(player, cards[0])

    def buy_phase(self, player):
        self.phase = "buy"
        treasures = cards_of_type(player.hand, "Treasure")
        for card in self.ask(
            player, "play treasures", "buy phase", treasures, 0, len(treasures)
        ):
            self.play_card(player, card)

        while player.buys > 0:
            options = self.cards_up_to(player.coins)
            cards = self.ask(player, "buy", "buy phase", options, 0, 1)
            if not cards:
                return
            player.buys -= 1
            player.coins -= CARDS[cards[0]].cost
            self.announce(player, "buy", cards)
            self.gain(player, cards[0])

    def cleanup_phase(self, player):
        self.phase = "cleanup"
        self.log.write(player.name, "CLEANUP", ", ".join(player.in_play + player.hand))
        player.discard_pile += player.in_play + player.hand
        player.in_play = []
        player.hand = []
        self.draw_cards(player, 5)

    def is_over(self):
        empty_piles = [card for card, count in self.supply.items() if count == 0]
        return "Province" in empty_piles or len(empty_piles) >= 3

    def winners(self):
        """Most points wins, then fewest turns. A tie on both is shared."""

        def rank(player):
            return (player.points(), -player.turns_taken)

        best = max(rank(player) for player in self.players)
        return [player.name for player in self.players if rank(player) == best]

    def send_result(self):
        self.phase = "game over"
        self.send_state()
        self.broadcast(
            {
                "type": "game_over",
                "reason": "finished",
                "winners": self.winners(),
                "scores": [
                    {
                        "player": player.name,
                        "points": player.points(),
                        "turns": player.turns_taken,
                        "cards": dict(Counter(player.all_cards())),
                    }
                    for player in self.players
                ],
            }
        )

    # --- Things that happen to cards. Every change is logged here. ---

    def play_card(self, player, card):
        player.hand.remove(card)
        player.in_play.append(card)
        self.announce(player, "play", [card])
        CARDS[card].play(self, player)

    def draw_cards(self, player, count):
        drawn = []
        while len(drawn) < count:
            if not player.deck:
                if not player.discard_pile:
                    break  # nothing left to draw anywhere
                self.shuffle_discard_into_deck(player)
            card = player.deck.pop(0)
            player.hand.append(card)
            drawn.append(card)
        # Opponents only learn how many cards were drawn, not which ones.
        self.log.write(player.name, "DRAW", ", ".join(drawn))
        self.broadcast(
            {
                "type": "event",
                "player": player.name,
                "action": "draw",
                "count": len(drawn),
            }
        )

    def shuffle_discard_into_deck(self, player):
        player.deck = player.discard_pile
        player.discard_pile = []
        self.random.shuffle(player.deck)
        self.announce(player, "shuffle")
        self.log.write(player.name, "NEW DECK", "top first: " + ", ".join(player.deck))

    def discard(self, player, cards):
        for card in cards:
            player.hand.remove(card)
            player.discard_pile.append(card)
        self.announce(player, "discard", cards)

    def trash(self, player, card):
        player.hand.remove(card)
        self.trash_pile.append(card)
        self.announce(player, "trash", [card])

    def gain(self, player, card, to_hand=False):
        self.supply[card] -= 1
        if to_hand:
            player.hand.append(card)
            self.announce(player, "gain to hand", [card])
        else:
            player.discard_pile.append(card)
            self.announce(player, "gain", [card])

    # --- Questions the card functions ask about the game ---

    def cards_up_to(self, cost):
        """Cards still in the supply that cost this much or less."""
        return [
            card
            for card, count in self.supply.items()
            if count > 0 and CARDS[card].cost <= cost
        ]

    def opponents_of(self, player):
        """The other players in turn order, starting with the next player."""
        seat = self.players.index(player)
        return self.players[seat + 1 :] + self.players[:seat]

    def reveals_moat(self, player, attack):
        moats = ["Moat"] if "Moat" in player.hand else []
        revealed = self.ask(player, "reveal", attack, moats, 0, 1)
        if revealed:
            self.announce(player, "reveal", revealed)
        return bool(revealed)

    # --- Talking to the players ---

    def ask(self, player, action, source, options, minimum, maximum):
        """Ask one player to choose cards, and wait until the answer is legal.

        Returns the list of chosen card names. If there is nothing to choose
        from, the player is not asked and the list is empty.
        """
        if not options:
            return []
        self.send_state()
        self.decision_id += 1
        decision = {
            "type": "decision",
            "id": self.decision_id,
            "player": player.name,
            "action": action,
            "source": source,
            "options": list(options),
            "min": minimum,
            "max": maximum,
        }
        while True:
            player.connection.send(decision)
            reply = player.connection.receive()
            problem = find_problem(decision, reply)
            if problem is None:
                return reply["choices"]
            self.log.write(player.name, "REJECTED", problem)
            player.connection.send({"type": "error", "message": problem})

    def broadcast(self, message):
        for player in self.players:
            player.connection.send(message)

    def announce(self, player, action, cards=()):
        """Log something every player is allowed to see, and tell them about it."""
        self.log.write(player.name, action.upper(), ", ".join(cards))
        self.broadcast(
            {
                "type": "event",
                "player": player.name,
                "action": action,
                "cards": list(cards),
            }
        )

    def send_state(self):
        for player in self.players:
            player.connection.send(self.state_for(player))

    def state_for(self, viewer):
        """The game as one player sees it: only their own hand is listed."""
        return {
            "type": "state",
            "turn": self.turn_number,
            "current_player": self.current_player.name,
            "phase": self.phase,
            "actions": self.current_player.actions,
            "buys": self.current_player.buys,
            "coins": self.current_player.coins,
            "your_name": viewer.name,
            "your_hand": viewer.hand,
            "players": [
                {
                    "name": player.name,
                    "hand_count": len(player.hand),
                    "deck_count": len(player.deck),
                    "discard_count": len(player.discard_pile),
                    "discard_top": (player.discard_pile or [None])[-1],
                    "in_play": player.in_play,
                }
                for player in self.players
            ],
            "supply": self.supply,
            "trash": self.trash_pile,
        }

    # --- Auditing ---

    def log_all_cards(self):
        for player in self.players:
            self.log.write(player.name, "HAND", ", ".join(player.hand))
            self.log.write(player.name, "DECK", "top first: " + ", ".join(player.deck))
            self.log.write(
                player.name,
                "DISCARD PILE",
                "top last: " + ", ".join(player.discard_pile),
            )

    def count_all_cards(self):
        total = Counter(self.supply) + Counter(self.trash_pile)
        for player in self.players:
            total += Counter(player.all_cards())
        return total

    def check_no_cards_lost(self):
        """Cards only ever move around, so the totals must never change."""
        now = self.count_all_cards()
        if now == self.starting_cards:
            self.log.write("server", "CARD CHECK OK", f"{now.total()} cards")
            return True
        missing = dict(self.starting_cards - now)
        extra = dict(now - self.starting_cards)
        self.log.write(
            "server", "CARD CHECK FAILED", f"missing {missing} extra {extra}"
        )
        return False


def find_problem(decision, reply):
    """Explain why a reply to a decision is not legal, or return None if it is."""
    if not isinstance(reply, dict) or reply.get("type") != "choice":
        return "expected a JSON object with type 'choice'"
    if reply.get("decision_id") != decision["id"]:
        return f"expected decision_id {decision['id']}"
    choices = reply.get("choices")
    if not isinstance(choices, list) or not all(isinstance(c, str) for c in choices):
        return "choices must be a list of card names"
    if not decision["min"] <= len(choices) <= decision["max"]:
        return f"choose between {decision['min']} and {decision['max']} cards"
    # Counter compares quantities too: two Coppers need two Coppers on offer.
    if not Counter(choices) <= Counter(decision["options"]):
        return "choices must come from the options"
    return None


# ---------------------------------------------------------------------------
# 4. Networking
# ---------------------------------------------------------------------------


class PlayerDisconnected(Exception):
    pass


class Connection:
    """Sends and receives JSON messages, one per line, for one player."""

    def __init__(self, sock, log):
        self.socket = sock
        self.reader = sock.makefile("r", encoding="utf-8", errors="replace")
        self.log = log
        self.name = "new player"

    def send(self, message):
        line = json.dumps(message)
        self.log.write(self.name, "SENT", line)
        try:
            self.socket.sendall((line + "\n").encode("utf-8"))
        except OSError:
            raise PlayerDisconnected(self.name) from None

    def receive(self):
        """Wait for one message. Returns None if it was not valid JSON."""
        try:
            line = self.reader.readline()
        except OSError:
            line = ""
        if not line:  # a closed connection reads as an empty string
            raise PlayerDisconnected(self.name)
        self.log.write(self.name, "RECEIVED", line.strip())
        try:
            return json.loads(line)
        except ValueError:
            return None

    def close(self):
        self.reader.close()
        self.socket.close()


def wait_for_players(listener, player_count, log):
    players = []
    while len(players) < player_count:
        sock, address = listener.accept()
        connection = Connection(sock, log)
        try:
            message = connection.receive()
            if not isinstance(message, dict) or message.get("type") != "join":
                connection.send({"type": "error", "message": "expected a join message"})
                connection.close()
                continue
            wanted_name = str(message.get("name") or "Player")
            name = make_unique(wanted_name, [player.name for player in players])
            connection.name = name
            connection.send(
                {
                    "type": "welcome",
                    "your_name": name,
                    "players_needed": player_count,
                    "cards": {
                        card: {"cost": info.cost, "types": info.types}
                        for card, info in CARDS.items()
                    },
                }
            )
        except PlayerDisconnected:
            connection.close()
            continue
        players.append(Player(name, connection))
        log.write(name, "JOINED", f"from {address[0]}")
        print(f"{name} joined ({len(players)} of {player_count})")
    return players


def make_unique(name, taken):
    """Names identify players in every message, so a second Nick becomes Nick 2."""
    unique = name
    number = 2
    while unique in taken:
        unique = f"{name} {number}"
        number += 1
    return unique


def run_game(listener, player_count, log, seed=None):
    """Wait for everyone to join, then play one game."""
    players = wait_for_players(listener, player_count, log)
    try:
        game = Game(players, log, seed)
        game.play()
        print(f"Game over. Winner: {', '.join(game.winners())}")
    except PlayerDisconnected as error:
        reason = f"{error} disconnected"
        print(f"Game over. {reason}")
        log.write("server", "GAME ENDED", reason)
        for player in players:
            try:
                player.connection.send(
                    {"type": "game_over", "reason": reason, "winners": [], "scores": []}
                )
            except PlayerDisconnected:
                pass  # this is the player who left
    except Exception:
        log.write("server", "CRASH", traceback.format_exc())
        raise
    finally:
        for player in players:
            player.connection.close()


def main():
    parser = argparse.ArgumentParser(description="Host one game of Dominion.")
    parser.add_argument("--players", type=int, choices=[2, 3, 4], default=2)
    parser.add_argument("--debug", action="store_true", help="write a log to logs/")
    parser.add_argument("--seed", type=int, help="repeat the shuffles of a past game")
    args = parser.parse_args()

    # Stop an unusual player name from crashing print() on some terminals.
    sys.stdout.reconfigure(errors="replace")

    log = DebugLog(Path(__file__).parent / "logs" if args.debug else None)
    # An empty host means "listen on every network interface", including the LAN.
    with socket.create_server(("", PORT)) as listener:
        print(f"Waiting for {args.players} players on port {PORT}")
        run_game(listener, args.players, log, args.seed)
    log.close()


if __name__ == "__main__":
    main()
