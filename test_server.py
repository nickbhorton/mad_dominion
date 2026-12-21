"""Run with: uv run -m unittest

Most tests use FakeConnection, which answers from a script instead of a socket.
"""

import random
import socket
import tempfile
import threading
import unittest
from pathlib import Path

import server
from client import ServerConnection
from server import CARDS, Connection, DebugLog, Game, Player


class FakeConnection:
    """Gives each decision the next scripted answer and remembers every message."""

    def __init__(self):
        self.answers = []
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def receive(self):
        return {
            "type": "choice",
            "decision_id": self.sent[-1]["id"],
            "choices": self.answers.pop(0),
        }

    def sent_of_type(self, message_type):
        return [message for message in self.sent if message["type"] == message_type]


def new_game(player_count=2):
    names = ["Ann", "Bob", "Cat", "Dan"][:player_count]
    players = [Player(name, FakeConnection()) for name in names]
    return Game(players, DebugLog(), seed=1)


class CardTests(unittest.TestCase):
    def setUp(self):
        self.game = new_game()
        self.ann, self.bob = self.game.players

    def play(self, card, hand=(), deck=(), answers=()):
        """Ann plays one card with a known hand and deck."""
        self.ann.hand = [card, *hand]
        self.ann.deck = list(deck)
        self.ann.discard_pile = []
        self.ann.connection.answers = list(answers)
        self.game.play_card(self.ann, card)
        self.assertEqual(self.ann.connection.answers, [], "unused answers")

    def test_cellar(self):
        self.play(
            "Cellar",
            hand=["Estate", "Estate", "Copper"],
            deck=["Gold", "Silver", "Duchy"],
            answers=[["Estate", "Estate"]],
        )
        self.assertEqual(self.ann.hand, ["Copper", "Gold", "Silver"])
        self.assertEqual(self.ann.discard_pile, ["Estate", "Estate"])
        self.assertEqual(self.ann.actions, 2)

    def test_market(self):
        self.play("Market", deck=["Gold", "Silver"])
        self.assertEqual(self.ann.hand, ["Gold"])
        self.assertEqual((self.ann.actions, self.ann.buys, self.ann.coins), (2, 2, 1))

    def test_merchant_pays_on_first_silver_only(self):
        self.play("Merchant", hand=["Silver", "Silver"], deck=["Gold"])
        self.assertEqual(self.ann.actions, 2)
        self.game.play_card(self.ann, "Silver")
        self.assertEqual(self.ann.coins, 3)
        self.game.play_card(self.ann, "Silver")
        self.assertEqual(self.ann.coins, 5)

    def test_two_merchants_both_pay(self):
        self.play("Merchant", hand=["Merchant", "Silver"], deck=["Gold", "Gold"])
        self.game.play_card(self.ann, "Merchant")
        self.game.play_card(self.ann, "Silver")
        self.assertEqual(self.ann.coins, 4)

    def test_militia(self):
        self.bob.hand = ["Copper", "Copper", "Estate", "Estate", "Gold"]
        self.bob.connection.answers = [["Estate", "Estate"]]
        self.play("Militia")
        self.assertEqual(self.ann.coins, 2)
        self.assertEqual(self.bob.hand, ["Copper", "Copper", "Gold"])

    def test_militia_ignores_small_hands(self):
        self.bob.hand = ["Copper", "Copper", "Estate"]
        self.play("Militia")
        self.assertEqual(self.bob.connection.sent_of_type("decision"), [])

    def test_moat_blocks_militia(self):
        self.bob.hand = ["Moat", "Copper", "Estate", "Estate", "Gold"]
        self.bob.connection.answers = [["Moat"]]
        self.play("Militia")
        self.assertEqual(len(self.bob.hand), 5)

    def test_moat_can_stay_hidden(self):
        self.bob.hand = ["Moat", "Copper", "Estate", "Estate", "Gold"]
        self.bob.connection.answers = [[], ["Estate", "Estate"]]
        self.play("Militia")
        self.assertEqual(self.bob.hand, ["Moat", "Copper", "Gold"])

    def test_mine(self):
        self.play("Mine", hand=["Silver", "Estate"], answers=[["Silver"], ["Gold"]])
        self.assertEqual(self.ann.hand, ["Estate", "Gold"])
        self.assertEqual(self.game.trash_pile, ["Silver"])
        trash, gain = self.ann.connection.sent_of_type("decision")
        self.assertEqual(trash["options"], ["Silver"])
        self.assertCountEqual(gain["options"], ["Copper", "Silver", "Gold"])

    def test_mine_is_optional(self):
        self.play("Mine", hand=["Silver"], answers=[[]])
        self.assertEqual(self.ann.hand, ["Silver"])

    def test_moat_draws_two(self):
        self.play("Moat", deck=["Gold", "Silver", "Copper"])
        self.assertEqual(self.ann.hand, ["Gold", "Silver"])

    def test_remodel(self):
        self.play("Remodel", hand=["Gold"], answers=[["Gold"], ["Province"]])
        self.assertEqual(self.ann.hand, [])
        self.assertEqual(self.ann.discard_pile, ["Province"])
        self.assertEqual(self.game.trash_pile, ["Gold"])

    def test_remodel_with_empty_hand(self):
        self.play("Remodel")
        self.assertEqual(self.game.trash_pile, [])

    def test_smithy(self):
        self.play("Smithy", deck=["Gold", "Silver", "Copper", "Estate"])
        self.assertEqual(self.ann.hand, ["Gold", "Silver", "Copper"])

    def test_village(self):
        self.play("Village", deck=["Gold", "Silver"])
        self.assertEqual(self.ann.hand, ["Gold"])
        self.assertEqual(self.ann.actions, 3)

    def test_workshop(self):
        self.play("Workshop", answers=[["Smithy"]])
        self.assertEqual(self.ann.discard_pile, ["Smithy"])
        self.assertEqual(self.game.supply["Smithy"], 9)
        options = self.ann.connection.sent_of_type("decision")[0]["options"]
        self.assertTrue(all(CARDS[card].cost <= 4 for card in options))


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.game = new_game()
        self.ann, self.bob = self.game.players

    def test_supply_sizes(self):
        for player_count, victory, copper, curse in [
            (2, 8, 46, 10),
            (3, 12, 39, 20),
            (4, 12, 32, 30),
        ]:
            supply = server.make_supply(player_count)
            self.assertEqual(len(supply), 17)
            self.assertEqual(supply["Province"], victory)
            self.assertEqual(supply["Copper"], copper)
            self.assertEqual(supply["Curse"], curse)

    def test_drawing_reshuffles_the_discard_pile(self):
        self.ann.deck = ["Gold"]
        self.ann.discard_pile = ["Copper", "Estate"]
        self.game.draw_cards(self.ann, 5)
        self.assertEqual(self.ann.hand[0], "Gold")
        self.assertCountEqual(self.ann.hand, ["Gold", "Copper", "Estate"])
        self.assertEqual(self.ann.discard_pile, [])

    def test_whole_turn(self):
        self.ann.hand = ["Village", "Market", "Copper", "Silver", "Estate"]
        self.ann.deck = ["Copper", "Gold"] + ["Estate"] * 5
        self.ann.discard_pile = []
        self.game.starting_cards = self.game.count_all_cards()
        self.ann.connection.answers = [
            ["Village"],
            ["Market"],
            ["Copper", "Silver", "Copper", "Gold"],  # with Market, 8 coins
            ["Province"],
            ["Copper"],  # the extra buy from Market
        ]
        self.game.take_turn(self.ann)
        self.assertEqual(self.ann.connection.answers, [])
        self.assertEqual(self.ann.hand, ["Estate"] * 5)
        self.assertIn("Province", self.ann.discard_pile)
        self.assertEqual(self.ann.in_play, [])
        self.assertTrue(self.game.check_no_cards_lost())

    def test_card_check_notices_a_lost_card(self):
        self.ann.discard_pile.pop()
        self.assertFalse(self.game.check_no_cards_lost())

    def test_game_ends_when_provinces_run_out(self):
        self.assertFalse(self.game.is_over())
        self.game.supply["Province"] = 0
        self.assertTrue(self.game.is_over())

    def test_game_ends_when_three_piles_run_out(self):
        self.game.supply["Moat"] = self.game.supply["Curse"] = 0
        self.assertFalse(self.game.is_over())
        self.game.supply["Village"] = 0
        self.assertTrue(self.game.is_over())

    def test_scoring(self):
        self.ann.deck = ["Province", "Curse"]
        self.ann.hand = ["Duchy"]
        self.ann.discard_pile = ["Estate", "Gold"]
        self.assertEqual(self.ann.points(), 9)

    def test_tie_goes_to_fewer_turns(self):
        self.ann.turns_taken = 5
        self.bob.turns_taken = 4
        self.assertEqual(self.game.winners(), ["Bob"])
        self.bob.turns_taken = 5
        self.assertEqual(self.game.winners(), ["Ann", "Bob"])

    def test_illegal_choices_are_asked_again(self):
        self.ann.connection.answers = [
            ["Gold"],  # not an option
            ["Copper", "Copper"],  # only one Copper on offer
            [],  # too few
            "Copper",  # not a list
            [["Copper"]],  # not a card name
            ["Copper"],
        ]
        chosen = self.game.ask(self.ann, "discard", "test", ["Copper", "Estate"], 1, 2)
        self.assertEqual(chosen, ["Copper"])
        self.assertEqual(len(self.ann.connection.sent_of_type("error")), 5)

    def test_state_hides_other_hands(self):
        self.ann.hand = ["Gold"]
        self.bob.hand = ["Moat"]
        self.bob.deck = ["Militia"]
        state = self.game.state_for(self.ann)
        self.assertEqual(state["your_hand"], ["Gold"])
        self.assertNotIn("Moat", str(state["players"]))
        self.assertNotIn("Militia", str(state["players"]))


class NetworkTests(unittest.TestCase):
    """Real games over localhost, with the server running in a second thread."""

    def start_server(self, player_count, log):
        listener = socket.create_server(("127.0.0.1", 0))  # 0 picks a free port
        self.addCleanup(listener.close)
        thread = threading.Thread(
            target=server.run_game, args=(listener, player_count, log, 7), daemon=True
        )
        thread.start()
        return thread, listener.getsockname()[1]

    def random_player(self, name, port, results):
        choose = random.Random(name)
        connection = ServerConnection("127.0.0.1", name, port)
        while True:
            message = connection.receive()
            if message["type"] == "decision":
                count = choose.randint(message["min"], message["max"])
                connection.answer(message, choose.sample(message["options"], count))
            elif message["type"] == "error":
                results.append(message)
            elif message["type"] == "game_over":
                results.append(message)
                connection.close()
                return

    def test_random_players_finish_a_game(self):
        for player_count in (2, 4):
            with (
                self.subTest(players=player_count),
                tempfile.TemporaryDirectory() as folder,
            ):
                log = DebugLog(Path(folder))
                server_thread, port = self.start_server(player_count, log)
                results = []
                threads = [
                    threading.Thread(
                        target=self.random_player,
                        args=("Bot", port, results),
                        daemon=True,
                    )
                    for _ in range(player_count)
                ]
                for thread in threads:
                    thread.start()
                for thread in [server_thread, *threads]:
                    thread.join(timeout=60)
                    self.assertFalse(thread.is_alive(), "the game got stuck")
                log.close()

                self.assertEqual(len(results), player_count)
                for result in results:
                    self.assertEqual(result["reason"], "finished")
                text = next(Path(folder).glob("*.log")).read_text(encoding="utf-8")
                self.assertIn("CARD CHECK OK", text)
                self.assertNotIn("CARD CHECK FAILED", text)
                self.assertNotIn("REJECTED", text)

    def test_disconnect_ends_the_game(self):
        server_thread, port = self.start_server(2, DebugLog())
        stays = ServerConnection("127.0.0.1", "Stays", port)
        leaves = ServerConnection("127.0.0.1", "Leaves", port)
        leaves.receive()  # welcome
        leaves.close()
        while (message := stays.receive())["type"] != "game_over":
            if message["type"] == "decision":
                stays.answer(message, [])
        self.assertEqual(message["reason"], "Leaves disconnected")
        stays.close()
        server_thread.join(timeout=10)
        self.assertFalse(server_thread.is_alive())

    def test_bad_json_is_reported_not_fatal(self):
        ours, theirs = socket.socketpair()
        connection = Connection(ours, DebugLog())
        theirs.sendall(b"not json\n")
        self.assertIsNone(connection.receive())
        connection.close()
        theirs.close()


if __name__ == "__main__":
    unittest.main()
