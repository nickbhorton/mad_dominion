"""Bare-bones Tkinter window for playing Dominion.

The window shows the state as text. Each decision becomes one checkbox per
option plus a Confirm button. The server checks every choice, so this file
contains no rules.
"""

import argparse
import queue
import threading
import tkinter as tk

from client import ServerConnection


class GameWindow:
    def __init__(self, root, server):
        self.root = root
        self.server = server
        self.cards = {}  # card costs and types, sent in the welcome message

        self.state_label = tk.Label(root, justify="left", font="Consolas 11")
        self.state_label.pack(anchor="w")
        self.log = tk.Listbox(root, width=80, height=10)
        self.log.pack(fill="both", expand=True)
        self.prompt = tk.Label(root, text="Waiting for players to join")
        self.prompt.pack()
        self.choice_area = tk.Frame(root)
        self.choice_area.pack()

        # Waiting for the server would freeze the window, so a background
        # thread waits instead and passes messages over through a queue.
        self.messages = queue.Queue()
        threading.Thread(target=self.receive_messages, daemon=True).start()
        self.check_messages()

    def receive_messages(self):
        """Runs in the background thread. It must not touch the window."""
        while True:
            try:
                message = self.server.receive()
            except OSError:
                message = None
            if message is None:
                message = {"type": "disconnected"}
            self.messages.put(message)
            if message["type"] in ("game_over", "disconnected"):
                return

    def check_messages(self):
        """Handle everything in the queue, then look again in 100 ms."""
        while not self.messages.empty():
            self.handle(self.messages.get())
        self.root.after(100, self.check_messages)

    def handle(self, message):
        match message["type"]:
            case "welcome":
                self.cards = message["cards"]
                self.root.title(f"Dominion - {message['your_name']}")
            case "state":
                self.state_label["text"] = self.describe_state(message)
            case "event":
                details = message.get("count", ", ".join(message.get("cards", [])))
                self.add_to_log(f"{message['player']}: {message['action']} {details}")
            case "error":
                self.add_to_log(f"Not allowed: {message['message']}")
            case "decision":
                self.show_decision(message)
            case "game_over":
                self.clear_choices("Game over")
                self.add_to_log(f"Game over: {message['reason']}")
                for score in message["scores"]:
                    self.add_to_log(f"{score['player']}: {score['points']} points")
                self.add_to_log(f"Winner: {', '.join(message['winners']) or 'nobody'}")
            case "disconnected":
                self.clear_choices("Lost connection to the server")

    def describe_state(self, state):
        lines = [
            f"Turn {state['turn']}: {state['current_player']}, {state['phase']} phase",
            f"Actions {state['actions']}  Buys {state['buys']}  Coins {state['coins']}",
            "",
            "Supply (cost, number left):",
        ]
        for card, count in state["supply"].items():
            lines.append(f"  {card:<10} ${self.cards[card]['cost']}  {count}")
        lines.append("")
        for player in state["players"]:
            lines.append(
                f"{player['name']}: hand {player['hand_count']}, "
                f"deck {player['deck_count']}, discard {player['discard_count']}, "
                f"in play: {', '.join(player['in_play'])}"
            )
        lines += ["", f"Your hand: {', '.join(state['your_hand'])}"]
        return "\n".join(lines)

    def show_decision(self, decision):
        self.clear_choices(
            f"{decision['source']}: {decision['action']} "
            f"(choose {decision['min']} to {decision['max']})"
        )
        ticks = []
        for card in decision["options"]:
            tick = tk.BooleanVar(self.root)
            ticks.append(tick)
            tk.Checkbutton(self.choice_area, text=card, variable=tick).pack(side="left")

        def confirm():
            chosen = [
                card
                for card, tick in zip(decision["options"], ticks, strict=True)
                if tick.get()
            ]
            self.clear_choices("Waiting for other players")
            self.server.answer(decision, chosen)

        tk.Button(self.choice_area, text="Confirm", command=confirm).pack(side="left")

    def clear_choices(self, prompt):
        self.prompt["text"] = prompt
        for widget in self.choice_area.winfo_children():
            widget.destroy()

    def add_to_log(self, line):
        self.log.insert("end", line)
        self.log.see("end")


def main():
    parser = argparse.ArgumentParser(description="Play Dominion in a window.")
    parser.add_argument("host", help="the server's IP address, or localhost")
    parser.add_argument("--name", default="Player")
    args = parser.parse_args()

    root = tk.Tk()
    GameWindow(root, ServerConnection(args.host, args.name))
    root.mainloop()


if __name__ == "__main__":
    main()
