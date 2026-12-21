"""Terminal client for the Dominion server.

ServerConnection is everything a GUI needs. The code below it is only the
terminal version of "show the message, then ask the player".
"""

import argparse
import json
import socket

PORT = 5000


class ServerConnection:
    """Joins a game, then sends and receives JSON messages, one per line."""

    def __init__(self, host, name, port=PORT):
        self.socket = socket.create_connection((host, port))
        self.reader = self.socket.makefile("r", encoding="utf-8")
        self.send({"type": "join", "name": name})

    def send(self, message):
        self.socket.sendall((json.dumps(message) + "\n").encode("utf-8"))

    def receive(self):
        """Wait for the next message. Returns None once the server has gone."""
        line = self.reader.readline()
        return json.loads(line) if line else None

    def answer(self, decision, choices):
        """Reply to a decision with a list of card names taken from its options."""
        self.send({"type": "choice", "decision_id": decision["id"], "choices": choices})

    def close(self):
        self.reader.close()
        self.socket.close()


def ask_in_terminal(decision):
    """Show the options as a numbered list and return the chosen card names."""
    options = decision["options"]
    print(f"\n{decision['source']}: {decision['action']}")
    for number, card in enumerate(options, start=1):
        print(f"  {number}. {card}")
    typed = input(
        f"Choose {decision['min']} to {decision['max']}, "
        "as numbers separated by spaces (Enter for none): "
    )
    return [options[int(number) - 1] for number in typed.split()]


def main():
    parser = argparse.ArgumentParser(description="Join a game of Dominion.")
    parser.add_argument("host", help="the server's IP address, or localhost")
    parser.add_argument("--name", default="Player")
    args = parser.parse_args()

    server = ServerConnection(args.host, args.name)
    while True:
        message = server.receive()
        if message is None:
            print("The server closed the connection.")
            break
        print(json.dumps(message, indent=2))
        if message["type"] == "decision":
            server.answer(message, ask_in_terminal(message))
        elif message["type"] == "game_over":
            break
    server.close()


if __name__ == "__main__":
    main()
