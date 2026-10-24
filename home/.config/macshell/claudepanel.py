"""Ask Claude: a menu-bar dropdown that runs Claude Code headless and shows progress.

Runs `claude -p` with stream-json in/out. Permission questions (`can_use_tool`) and Claude's
own multiple-choice questions (AskUserQuestion) are answered from the panel; the waybar
module shows the state (idle / working with a timer / needs you / done).
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

from gi.repository import GLib, Gtk, GtkLayerShell, Pango

from common import Overlay, glass, icon_image, run
import voice

HOME = os.path.expanduser("~")
STATUS_FILE = os.path.join(HOME, ".cache", "macshell", "claude.json")
WAYBAR_SIGNAL = 8  # matches "signal" of custom/claude in the waybar config


def claude_binary():
    return shutil.which("claude") or os.path.join(HOME, ".local", "bin", "claude")


def markup(text):
    """Very small Markdown subset -> Pango markup (bold, inline code, headings)."""
    out = []
    for line in GLib.markup_escape_text(text).split("\n"):
        heading = re.match(r"^#{1,6}\s+(.*)", line)
        if heading:
            line = f"<b>{heading.group(1)}</b>"
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", line)
        line = re.sub(r"`([^`]+)`", r"<tt>\1</tt>", line)
        line = re.sub(r"^(\s*)[-*] ", r"\1• ", line)
        out.append(line)
    return "\n".join(out)


def describe_tool(name, inp):
    for key in ("command", "file_path", "path", "pattern", "query", "url", "description"):
        if isinstance(inp.get(key), str) and inp[key]:
            return inp[key]
    return ""


class ClaudeSession:
    """One `claude -p` process; messages are delivered to on_message on the GTK main loop."""

    def __init__(self, on_message, on_exit):
        self.on_message, self.on_exit = on_message, on_exit
        self.proc = subprocess.Popen(
            [claude_binary(), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
             "--verbose", "--permission-mode", "default", "--permission-prompt-tool", "stdio"],
            cwd=HOME, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, bufsize=1, start_new_session=True)
        threading.Thread(target=self._read, daemon=True).start()
        self.send({"type": "control_request", "request_id": str(uuid.uuid4()),
                   "request": {"subtype": "initialize"}})

    def _read(self):
        for line in self.proc.stdout:
            try:
                GLib.idle_add(self.on_message, json.loads(line))
            except ValueError:
                continue
        GLib.idle_add(self.on_exit, self)

    def send(self, obj):
        try:
            self.proc.stdin.write(json.dumps(obj) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError, OSError):
            pass

    def ask(self, text):
        self.send({"type": "user", "message": {"role": "user", "content": text}})

    def respond(self, request_id, response):
        self.send({"type": "control_response",
                   "response": {"subtype": "success", "request_id": request_id, "response": response}})

    def interrupt(self):
        self.send({"type": "control_request", "request_id": str(uuid.uuid4()),
                   "request": {"subtype": "interrupt"}})

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.terminate()
        except OSError:
            pass


class ClaudePanel(Overlay):
    def __init__(self, app):
        super().__init__(app, "macshell-claude", halign=Gtk.Align.END, margins=(36, 230, 0, 0),
                         keyboard=GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.session = None
        self.state = "idle"        # idle | working | waiting | done | error
        self.turn_started = None
        self.last_duration = None
        self.pending = []          # unanswered control requests (permission / questions)
        self.panel.set_size_request(440, -1)
        self.panel.set_spacing(8)
        glass(self.panel, "claude-panel")
        self.glow, self.corner_radius = True, 20

        header = Gtk.Box(spacing=8)
        title = Gtk.Label(label="✦  Claude", xalign=0)
        title.get_style_context().add_class("claude-title")
        header.pack_start(title, False, False, 0)
        self.status = Gtk.Label(xalign=0)
        self.status.get_style_context().add_class("claude-status")
        header.pack_start(self.status, True, True, 0)
        self.stop_btn = self._small_button("media-playback-stop-symbolic", "Stop", self.stop)
        header.pack_end(self._small_button("list-add-symbolic", "New chat", self.new_chat), False, False, 0)
        header.pack_end(self.stop_btn, False, False, 0)
        self.panel.pack_start(header, False, False, 0)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_propagate_natural_height(True)
        self.scroll.set_max_content_height(460)
        self.log = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.log.get_style_context().add_class("claude-log")
        self.scroll.add(self.log)
        self.panel.pack_start(self.scroll, False, False, 0)
        self.empty = Gtk.Label(label="Ask Claude to do something on this computer.\n"
                                     "It will ask before running commands or editing files.",
                               justify=Gtk.Justification.CENTER)
        self.empty.get_style_context().add_class("claude-empty")
        self.log.pack_start(self.empty, False, False, 12)

        # Dictation: a level meter that slides open above the input while listening / transcribing
        self.voice_bar = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
                                      transition_duration=180)
        vbox = Gtk.Box(spacing=8)
        vbox.get_style_context().add_class("claude-voice")
        self.voice_label = Gtk.Label(label="Listening…", xalign=0)
        self.voice_label.get_style_context().add_class("claude-status")
        self.wave = voice.Wave()
        vbox.pack_start(self.voice_label, False, False, 0)
        vbox.pack_start(self.wave, True, True, 0)
        self.voice_done = self._small_button("object-select-symbolic", "Done", self._voice_finish)
        vbox.pack_end(self._small_button("window-close-symbolic", "Cancel", self._voice_cancel), False, False, 0)
        vbox.pack_end(self.voice_done, False, False, 0)
        self.voice_bar.add(vbox)
        self.panel.pack_start(self.voice_bar, False, False, 0)
        self.recorder = None
        self.transcriber = voice.Transcriber()

        bar = Gtk.Box(spacing=6)
        bar.get_style_context().add_class("claude-input")
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Ask Claude…")
        self.entry.set_hexpand(True)
        self.entry.get_style_context().add_class("claude-entry")
        self.entry.connect("activate", lambda *_: self.submit())
        bar.pack_start(self.entry, True, True, 0)
        if voice.available():
            bar.pack_start(self._small_button("audio-input-microphone-symbolic", "Dictate", self.listen),
                           False, False, 0)
        bar.pack_start(self._small_button("go-up-symbolic", "Send", self.submit), False, False, 0)
        self.panel.pack_start(bar, False, False, 0)

        GLib.timeout_add_seconds(1, self._tick)
        self._publish()

    def _small_button(self, icon, tip, fn):
        b = Gtk.Button()
        b.set_relief(Gtk.ReliefStyle.NONE)
        b.get_style_context().add_class("claude-icon-btn")
        b.add(icon_image(icon, 14))
        b.set_tooltip_text(tip)
        b.set_valign(Gtk.Align.CENTER)
        b.connect("clicked", lambda *_: fn())
        return b

    # ------------------------------------------------------------------ panel lifecycle

    def on_show(self):
        GLib.idle_add(self.entry.grab_focus)
        if self.state in ("done", "error"):
            self._set_state("idle")

    def open_panel(self):
        super().open_panel()
        self.stop_btn.set_visible(self.state in ("working", "waiting"))
        self._scroll_to_end()

    def close_panel(self):
        self._voice_cancel()
        super().close_panel()

    # ------------------------------------------------------------------ dictation

    @property
    def listening(self):
        return self.recorder is not None

    def listen(self, auto=False):
        """Speak instead of typing. auto=True (Super key) only starts if the mic is live and unmuted."""
        if self.recorder or not voice.available() or self.state in ("working", "waiting"):
            return
        if not voice.mic_ready():
            if not auto:
                self.voice_label.set_text("Microphone is muted")
                self.wave.reset()
                self.voice_bar.set_reveal_child(True)
                GLib.timeout_add(1600, lambda: self.voice_bar.set_reveal_child(False) or False)
            return
        self.transcriber.warm()
        self.voice_label.set_text("Listening…")
        self.voice_done.set_visible(True)
        self.wave.reset()
        self.voice_bar.show_all()
        self.voice_bar.set_reveal_child(True)
        self.recorder = voice.Recorder(self.wave.push, self._voice_recorded)
        self.recorder.start()

    def _voice_finish(self):
        if self.recorder:
            self.recorder.finish()

    def _voice_cancel(self):
        if self.recorder:
            self.recorder.cancel()

    def _voice_recorded(self, path):
        self._heard = self.recorder.heard if self.recorder else False
        self.recorder = None
        if path is None:
            self.voice_bar.set_reveal_child(False)
            return False
        self.voice_label.set_text("Transcribing…")
        self.voice_done.set_visible(False)
        self.wave.reset(busy=True)
        self.transcriber.transcribe(path, self._voice_text)
        return False

    def _voice_text(self, text):
        self.voice_bar.set_reveal_child(False)
        self.wave.reset()
        if text and self.get_visible():
            self.entry.set_text(text)
            if self._heard:
                self.submit()  # clear speech: send it, like Siri
            else:
                self.entry.grab_focus()  # unsure what it heard: let the user check it first
                self.entry.set_position(-1)
        return False

    # ------------------------------------------------------------------ state + waybar

    def _set_state(self, state):
        self.state = state
        self.stop_btn.set_visible(state in ("working", "waiting"))
        self._publish()

    def _elapsed(self):
        return int(time.time() - self.turn_started) if self.turn_started else 0

    def _publish(self):
        """Header text + waybar module (status file, then poke waybar to re-read it)."""
        if self.state == "working":
            text, header = f"✦  {self._elapsed()}s", f"Working · {self._elapsed()}s"
        elif self.state == "waiting":
            text, header = "✦  Needs you", "Waiting for your answer"
        elif self.state == "done":
            text = "✦  Done"
            header = f"Done in {self.last_duration:.1f}s" if self.last_duration else "Done"
        elif self.state == "error":
            text, header = "✦  Error", "Something went wrong"
        else:
            text, header = "✦  Ask Claude", ""
        self.status.set_text(header)
        os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
        tmp = STATUS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"text": text, "class": self.state,
                       "tooltip": header or "Ask Claude to do something"}, f)
        os.replace(tmp, STATUS_FILE)
        run(f"pkill -RTMIN+{WAYBAR_SIGNAL} -x waybar")

    def _tick(self):
        if self.state == "working":
            self._publish()
        return True

    # ------------------------------------------------------------------ transcript widgets

    def _add(self, widget):
        if self.empty.get_parent():
            self.log.remove(self.empty)
        self.log.pack_start(widget, False, False, 0)
        widget.show_all()
        self.scroll.queue_resize()  # re-measure so the transcript grows instead of scrolling early
        self._scroll_to_end()
        return widget

    def _scroll_to_end(self):
        def go():
            # GTK measures wrapped labels too wide inside a ScrolledWindow; size it from the real width
            width = self.scroll.get_allocated_width()
            if width > 1:
                natural = self.log.get_preferred_height_for_width(width)[1]
                self.scroll.set_min_content_height(min(natural, 460))
            adj = self.scroll.get_vadjustment()
            adj.set_value(adj.get_upper())
            return False
        GLib.timeout_add(50, go)

    def _label(self, text, cls, use_markup=False):
        lbl = Gtk.Label(xalign=0)
        if use_markup:
            lbl.set_markup(text)
        else:
            lbl.set_text(text)
        lbl.set_line_wrap(True)
        lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        lbl.set_max_width_chars(52)
        lbl.set_selectable(cls == "claude-answer")
        lbl.get_style_context().add_class(cls)
        return lbl

    def _step(self, text):
        self._add(self._label(text, "claude-step"))

    # ------------------------------------------------------------------ actions

    def submit(self):
        text = self.entry.get_text().strip()
        if not text or self.state in ("working", "waiting"):
            return
        self.entry.set_text("")
        if self.session is None:
            self.session = ClaudeSession(self.on_message, self.on_exit)
        self._add(self._label(text, "claude-user"))
        self.turn_started = time.time()
        self._thinking_shown = False
        self._set_state("working")
        self.session.ask(text)

    def stop(self):
        if self.session:
            self.session.interrupt()
            self._step("Stopped")

    def new_chat(self):
        if self.session:
            self.session.close()
            self.session = None
        for child in self.log.get_children():
            self.log.remove(child)
        self.log.pack_start(self.empty, False, False, 12)
        self.empty.show()
        self.pending = []
        self.turn_started = None
        self._set_state("idle")

    def on_exit(self, session):
        if session is self.session:
            self.session = None
            if self.state in ("working", "waiting"):
                self._add(self._label("Claude stopped unexpectedly.", "claude-error"))
                self._set_state("error")
        return False

    # ------------------------------------------------------------------ stream handling

    def on_message(self, msg):
        kind = msg.get("type")
        if kind == "system" and msg.get("subtype") == "thinking_tokens":
            if not self._thinking_shown:
                self._thinking_shown = True
                self.status.set_text(f"Thinking · {self._elapsed()}s")
        elif kind == "assistant":
            message = msg.get("message", {})
            if msg.get("thinking_duration_ms"):
                self._step(f"Thought for {msg['thinking_duration_ms'] / 1000:.1f}s")
            for block in message.get("content", []):
                if block.get("type") == "tool_use" and block.get("name") != "AskUserQuestion":
                    detail = describe_tool(block["name"], block.get("input", {}))
                    self._step(f"› {block['name']}" + (f": {detail}" if detail else ""))
            self._thinking_shown = False
        elif kind == "control_request" and msg.get("request", {}).get("subtype") == "can_use_tool":
            self._ask_permission(msg["request_id"], msg["request"])
        elif kind == "result":
            self.last_duration = (msg.get("duration_ms") or 0) / 1000
            text = msg.get("result") or ""
            if msg.get("is_error"):
                self._add(self._label(text or "Claude reported an error.", "claude-error"))
                self._set_state("error")
            else:
                if text:
                    self._add(self._label(markup(text), "claude-answer", use_markup=True))
                self._add(self._label(f"Done in {self.last_duration:.1f}s", "claude-step"))
                self._set_state("done")
            if not self.get_visible():
                first = text.strip().split("\n")[0][:120] if text else "Finished"
                run(f"notify-send -a Claude -i dialog-information 'Claude' {GLib.shell_quote(first)}")
        return False

    # ------------------------------------------------------------------ questions & permissions

    def _card(self):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.get_style_context().add_class("claude-card")
        return card

    def _buttons(self, card, specs):
        row = Gtk.Box(spacing=6, homogeneous=True)
        for label, fn, primary in specs:
            b = Gtk.Button(label=label)
            b.get_style_context().add_class("claude-btn")
            if primary:
                b.get_style_context().add_class("primary")
            b.connect("clicked", lambda _b, f=fn: f())
            row.pack_start(b, True, True, 0)
        card.pack_start(row, False, False, 0)
        return row

    def _waiting(self):
        self._set_state("waiting")
        if not self.get_visible():
            run("notify-send -a Claude -u critical -i dialog-question 'Claude needs you' "
                "'Click ✦ in the menu bar to answer'")

    def _resolved(self, card, summary):
        for child in card.get_children():
            card.remove(child)
        card.pack_start(self._label(summary, "claude-step"), False, False, 0)
        card.show_all()
        self.scroll.queue_resize()
        self._set_state("working")

    def _ask_permission(self, request_id, req):
        if req.get("tool_name") == "AskUserQuestion":
            self._ask_questions(request_id, req)
            return
        inp = req.get("input", {})
        card = self._card()
        name = req.get("display_name") or req.get("tool_name", "a tool")
        card.pack_start(self._label(f"Allow Claude to use {name}?", "claude-card-title"), False, False, 0)
        detail = inp.get("command") or inp.get("file_path") or inp.get("url") or json.dumps(inp)[:300]
        card.pack_start(self._label(detail, "claude-code"), False, False, 0)
        if req.get("description") and req.get("description") != detail:
            card.pack_start(self._label(req["description"], "claude-step"), False, False, 0)

        def answer(allow):
            if not self.session:
                return
            if allow:
                self.session.respond(request_id, {"behavior": "allow", "updatedInput": inp})
            else:
                self.session.respond(request_id, {"behavior": "deny", "message": "The user declined this action."})
            self._resolved(card, ("✓ Allowed " if allow else "✕ Denied ") + name)
        self._buttons(card, [("Deny", lambda: answer(False), False), ("Allow", lambda: answer(True), True)])
        self._add(card)
        self._waiting()

    def _ask_questions(self, request_id, req):
        inp = req.get("input", {})
        questions = inp.get("questions", [])
        answers = {}
        card = self._card()

        def done_if_complete():
            if len(answers) == len(questions) and self.session:
                self.session.respond(request_id, {"behavior": "allow",
                                                  "updatedInput": dict(inp, answers=answers)})
                self._resolved(card, "✓ " + "; ".join(answers.values()))

        for q in questions:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            box.pack_start(self._label(q.get("question", ""), "claude-card-title"), False, False, 0)
            opts = Gtk.FlowBox()
            opts.set_selection_mode(Gtk.SelectionMode.NONE)
            opts.set_max_children_per_line(2)
            opts.set_column_spacing(6)
            opts.set_row_spacing(6)

            def choose(label, q=q, box=box):
                answers[q.get("question", "")] = label
                box.set_sensitive(False)
                done_if_complete()
            for opt in q.get("options", []):
                b = Gtk.Button(label=opt.get("label", ""))
                b.set_tooltip_text(opt.get("description") or None)
                b.get_style_context().add_class("claude-btn")
                b.connect("clicked", lambda _b, l=opt.get("label", ""), c=choose: c(l))
                opts.add(b)
            box.pack_start(opts, False, False, 0)
            other = Gtk.Entry()
            other.set_placeholder_text("Other answer… (Enter)")
            other.get_style_context().add_class("claude-entry-small")
            other.connect("activate", lambda e, c=choose: e.get_text().strip() and c(e.get_text().strip()))
            box.pack_start(other, False, False, 0)
            card.pack_start(box, False, False, 0)
        self._add(card)
        self._waiting()
