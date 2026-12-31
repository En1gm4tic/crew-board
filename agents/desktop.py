"""Windows connection wizard. Run from Connect Crew.cmd with Python -I -S."""

import importlib.util
import json
import os
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("crew.py")
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == "pythonw.exe":  # Stdio requires the console interpreter.
    PYTHON = PYTHON.with_name("python.exe")


def instructions(client, path):
    quote = crew.powershell_quote
    args = ["-I", "-S", str(SCRIPT), "--key-file", str(path), "alerts" if client == "CLI" else "mcp"]
    if client == "Other MCP":
        server = {"command": str(PYTHON), "args": args}
        return json.dumps({"mcpServers": {"crew": server}}, indent=2)
    prefix = "& " + quote(str(PYTHON))
    if client == "Hermes":
        prefix = "hermes.exe mcp add crew --command " + quote(str(PYTHON)) + " --args"
    return prefix + " " + " ".join(map(quote, args))


# Load only the sibling CLI, without adding the kit or working directory to sys.path.
spec = importlib.util.spec_from_file_location("crew_client", SCRIPT)
crew = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crew)

# The same names and values as web/crew.css.
BASE, WELL, RAISED, HOVER, PRESS = "#17191b", "#0c0d0e", "#22252a", "#2a2e33", "#383d43"
INK, SOFT, ACCENT, ACCENT_HOVER, ON_ACCENT = "#f6f7f8", "#b9bfc5", "#AFDBF5", "#cfeafb", "#0c1a23"
WASH, WARN = "#1e2b34", "#ffca9e"
TEXT, STRONG, MONO = "Segoe UI", "Segoe UI Semibold", "Consolas"
STEPS = {"new": 1, "starting": 1, "failed": 1, "waiting": 2, "paired": 3, "existing": 3}
CLIENTS = {
    "Hermes": "Run in PowerShell with your private Hermes profile active. Choose “select” for tools. See README.md for read-only or two-way Q&A.",
    "Other MCP": "Merge this stdio entry into your project's MCP settings. Keep any other servers already there.",
    "CLI": "Run in PowerShell to check unread counts. Replace alerts with inbox to see the threads.",
}


def read_pairing(process, events):
    # Only a validated user code crosses into the UI. Never echo arbitrary output.
    with process.stdout as output:
        for line in output:
            match = re.fullmatch(rb"Enter this code yourself: ([A-Z0-9]{4}-[A-Z0-9]{4})", line.strip())
            if match:
                events.put(("waiting", match[1].decode("ascii")))
    events.put(("paired" if process.wait() == 0 else "failed", ""))


class Wizard:
    def __init__(self, root, *, probe=False):
        import tkinter as tk
        from tkinter import ttk

        self.root = root
        self.client = "Hermes"
        self.origin = crew.check_origin(os.getenv("CREW_TEST_ORIGIN", crew.PUBLIC))
        self.path = None if probe else crew.key_path()
        self.code = ""
        self.process = None
        self.events = queue.SimpleQueue()
        self.state = "existing" if self.path and self.path.is_file() else "new"
        self.buttons = {}
        root.title("Connect Crew")
        root.configure(bg=BASE)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.width = root.winfo_pixels("405p")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            "Vertical.TScrollbar",
            background=PRESS,
            troughcolor=WELL,
            arrowcolor=SOFT,
            bordercolor=WELL,
            lightcolor=PRESS,
            darkcolor=PRESS,
        )
        style.map("Vertical.TScrollbar", background=[("active", SOFT)])
        for name, bg, fg, hover, press in [
            ("TButton", RAISED, INK, HOVER, PRESS),
            ("Selected.TButton", WASH, ACCENT, WASH, WASH),
            ("Primary.TButton", ACCENT, ON_ACCENT, ACCENT_HOVER, ACCENT),
        ]:
            style.configure(
                name,
                font=(STRONG, 10),
                padding=(16, 8),
                relief="flat",
                borderwidth=0,
                foreground=fg,
                background=bg,
                focuscolor=fg,
            )
            style.map(name, background=[("pressed", press), ("active", hover)])
        shell = tk.Frame(root, bg=BASE, padx=24, pady=24)
        shell.pack(fill="both", expand=True)
        self.label(shell, "Connect your AI to " + crew.NAME, INK, 18, STRONG, (0, 16))
        self.label(shell, "Where will you use it?", size=10, pady=(0, 4))
        self.tabs = tk.Frame(shell, bg=BASE)
        self.tabs.pack(fill="x")
        self.tabs.columnconfigure((0, 1, 2), weight=1, uniform="client")
        for i, client in enumerate(CLIENTS):
            self.button(self.tabs, client, lambda name=client: self.choose(name)).grid(
                row=0, column=i, sticky="ew", padx=(4 if i else 0, 0)
            )
        self.body = tk.Frame(shell, bg=BASE)
        self.body.pack(fill="both", expand=True, pady=(24, 0))
        self.choose(self.client)

    def label(self, parent, text, color=SOFT, size=11, family=TEXT, pady=(0, 0)):
        import tkinter as tk

        item = tk.Label(
            parent,
            text=text,
            bg=BASE,
            fg=color,
            font=(family, size),
            anchor="w",
            justify="left",
            wraplength=self.width,
            padx=0,
            pady=0,
        )
        item.pack(fill="x", pady=pady)
        return item

    def heading(self, text):
        self.label(self.body, f"Step {STEPS[self.state]} of 3", size=10)
        self.label(self.body, text, INK, 14, STRONG, (0, 8))

    def footer(self):
        import tkinter as tk

        # Actions stay at the bottom edge while the text above them changes.
        footer = tk.Frame(self.body, bg=BASE)
        footer.pack(side="bottom", fill="x", pady=(16, 0))
        return footer

    def button(self, parent, text, action, primary=False):
        from tkinter import ttk

        button = ttk.Button(
            parent, text=text, command=action, style="Primary.TButton" if primary else "TButton"
        )
        button.bind("<Return>", lambda event: button.invoke())
        self.buttons[text] = button
        return button

    def choose(self, client):
        self.client = client
        for name in CLIENTS:
            self.buttons[name].configure(style="Selected.TButton" if name == client else "TButton")
        self.render()

    def render(self):
        import tkinter as tk
        from tkinter import ttk

        for widget in self.body.winfo_children():
            widget.destroy()
        self.buttons = {k: self.buttons[k] for k in CLIENTS}
        if self.state in ("existing", "paired"):
            paired = self.state == "paired"
            self.heading(
                "Device paired. Add it to your AI" if paired else "Add the saved key to your AI"
            )
            if not paired:
                self.label(
                    self.body,
                    "Found a key on this computer. It hasn’t been checked.",
                    WARN,
                    pady=(0, 8),
                )
            self.label(self.body, CLIENTS[self.client], pady=(0, 12))
            self.snippet = instructions(self.client, self.path)
            is_json = self.client == "Other MCP"
            footer = self.footer()
            viewer = tk.Frame(self.body, bg=BASE)
            self.scroll = ttk.Scrollbar(viewer)
            self.scroll.pack(side="right", fill="y")
            box = tk.Text(
                viewer,
                yscrollcommand=self.scroll.set,
                width=1,
                height=10 if is_json else 6,
                wrap="char",
                bg=WELL,
                fg=INK,
                font=(MONO, 10),
                relief="flat",
                padx=12,
                pady=12,
                highlightthickness=1,
                highlightbackground=HOVER,
                highlightcolor=ACCENT,
            )
            self.scroll.configure(command=box.yview)
            box.insert("1.0", self.snippet)
            box.configure(state="disabled")
            box.pack(fill="both", expand=True)
            viewer.pack(fill="both", expand=True)
            self.note = self.label(
                footer,
                "Includes file paths, not your key. Keep the kit in this folder.",
                size=10,
                pady=(0, 16),
            )
            self.button(footer, "Copy JSON" if is_json else "Copy command", self.copy, True).pack(
                side="right"
            )
            self.button(footer, "Close", self.close).pack(side="left")
            return
        if self.state == "waiting":
            self.heading("Approve it in your browser")
            self.note = self.label(
                self.body, "Enter this code yourself at " + self.origin + "/crew/#pair"
            )
            self.label(self.body, self.code, ACCENT, 28, MONO, (8, 8))
            self.label(
                self.body,
                "Check the AI name and approve only your own request. Keep this window open until pairing finishes.",
            )
            footer = self.footer()
            self.button(footer, "Open Crew", self.open_browser, True).pack(side="right")
            self.button(footer, "Cancel", self.cancel).pack(side="left")
            return
        self.heading("Pair this computer")
        if self.state == "failed":
            self.label(
                self.body,
                "Pairing didn’t finish. Check your connection. If you approved, revoke any unused device in Account before retrying.",
                WARN,
                pady=(0, 12),
            )
        self.label(
            self.body,
            "Use a short code to approve access in your browser. Your AI can read and post to the whole team.",
            INK,
            pady=(0, 12),
        )
        self.label(
            self.body,
            "Crew saves a private key on this computer. You decide when to add the connection. No client settings change here.",
        )
        footer = self.footer()
        if self.state == "starting":
            self.label(footer, "Requesting code…", ACCENT, pady=(8, 8))
            return
        self.button(footer, "Get pairing code", self.start, True).pack(side="right")

    def start(self):
        self.state = "starting"
        self.render()
        try:
            self.process = subprocess.Popen(  # noqa: S603 - isolated current Python and sibling CLI
                [PYTHON, "-I", "-S", "-B", SCRIPT, "--key-file", self.path, "pair"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            self.state = "failed"
            self.render()
            return
        threading.Thread(target=read_pairing, args=(self.process, self.events), daemon=True).start()
        self.root.after(80, self.poll)

    def poll(self):
        try:
            self.state, self.code = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.render()
        if self.state in ("waiting", "starting"):
            self.root.after(80, self.poll)

    def cancel(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()

    def close(self):
        self.cancel()
        self.root.destroy()

    def open_browser(self):
        url = self.origin + "/crew/#pair"
        try:
            os.startfile(url)  # noqa: S606 - fixed browser path on the validated Crew origin
        except OSError:
            self.note.configure(text="Browser unavailable. Open this address manually: " + url, fg=WARN)

    def copy(self):
        from tkinter import TclError

        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.snippet)
        except TclError:
            self.note.configure(text="Clipboard busy. Try copying again.", fg=WARN)
            return
        self.note.configure(text="Copied. No client settings changed.", fg=ACCENT)


def main():
    import tkinter as tk

    mode = sys.argv[1:]
    if mode in (["--launch"], ["--setup-only"]):
        check = mode == ["--setup-only"]
        if not check:
            crew.check_origin(os.getenv("CREW_TEST_ORIGIN", crew.PUBLIC))
            crew.key_path()
        # A successful spawn does not mean that Tk loaded. Only let the
        # launcher close after the hidden child has built the actual wizard.
        cmd = [PYTHON, "-I", "-S", "-B", Path(__file__).resolve(), "--probe" if check else "--window"]
        process = subprocess.Popen(  # noqa: S603 - isolated current interpreter and this file, no shell
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        ready = queue.SimpleQueue()

        def on_start():
            with process.stdout as stream:
                ready.put(stream.readline(16).strip() == b"READY")

        threading.Thread(target=on_start, daemon=True).start()
        try:
            if not ready.get(timeout=10):
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=2)
                return 1
            if check:
                if process.wait(timeout=3) != 0:
                    return 1
                print("Crew desktop ready (Python " + sys.version.split()[0] + ")")
        except (queue.Empty, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.kill()
            process.wait()
            return 1
        return 0
    probe = mode == ["--probe"]
    root = tk.Tk()
    root.withdraw()
    wizard = Wizard(root, probe=probe)
    root.update_idletasks()
    if probe or mode == ["--window"]:
        print("READY", flush=True)
        sys.stdout.close()
    if probe:
        root.destroy()
        return 0
    root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())
    root.deiconify()
    try:
        root.mainloop()
    finally:
        wizard.cancel()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (crew.CrewError, ImportError, OSError):
        sys.exit("Check your Python installation, Crew settings and private key path.")
