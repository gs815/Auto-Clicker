"""Auto Clicker: a small, dependency-free Windows mouse and keyboard repeater."""

from __future__ import annotations

import atexit
import ctypes
import json
import queue
import random
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from tkinter import filedialog, messagebox, ttk


if sys.platform != "win32":
    raise SystemExit("Auto Clicker currently supports Windows only.")


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_QUIT = 0x0012
MODIFIER_KEYS = {0x10, 0x11, 0x12, 0x5B, 0x5C}
LLMHF_INJECTED = 0x00000001
MAX_SEQUENCE_FILE_BYTES = 2 * 1024 * 1024
MAX_SEQUENCE_STEPS = 10_000


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", wintypes.DWORD), ("data", INPUTUNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.SetCursorPos.restype = wintypes.BOOL
try:
    set_physical_cursor_pos = user32.SetPhysicalCursorPos
except AttributeError:
    set_physical_cursor_pos = user32.SetCursorPos
set_physical_cursor_pos.argtypes = (ctypes.c_int, ctypes.c_int)
set_physical_cursor_pos.restype = wintypes.BOOL
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.GetMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
winmm.timeBeginPeriod.argtypes = (wintypes.UINT,)
winmm.timeBeginPeriod.restype = wintypes.UINT
winmm.timeEndPeriod.argtypes = (wintypes.UINT,)
winmm.timeEndPeriod.restype = wintypes.UINT


def send_mouse(flags: int) -> None:
    event = INPUT(type=INPUT_MOUSE)
    event.mi = MOUSEINPUT(0, 0, 0, flags, 0, 0)
    if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def send_key(vk: int, key_up: bool = False) -> None:
    event = INPUT(type=INPUT_KEYBOARD)
    event.ki = KEYBDINPUT(vk, 0, KEYEVENTF_KEYUP if key_up else 0, 0, 0)
    if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) != 1:
        raise ctypes.WinError(ctypes.get_last_error())


class RepeaterWorker(threading.Thread):
    """Runs one immutable repeat configuration without touching Tkinter."""

    def __init__(self, config: dict, events: queue.Queue):
        super().__init__(name="Auto Clicker repeater", daemon=False)
        self.config = config
        self.interval_lock = threading.Lock()
        self.events = events
        self.stop_event = threading.Event()
        self.held_input = None
        self.timer_resolution_requested = False
        self.error = None

    def request_stop(self):
        self.stop_event.set()

    def update_interval(self, variable, interval, minimum, maximum):
        with self.interval_lock:
            self.config["variable_interval"] = variable
            self.config["interval"] = interval
            self.config["interval_min"] = minimum
            self.config["interval_max"] = maximum

    def _interval_snapshot(self):
        with self.interval_lock:
            return (
                self.config["variable_interval"], self.config["interval"],
                self.config["interval_min"], self.config["interval_max"],
            )

    def run(self):
        error = None
        try:
            initial_delay = self.config["initial_delay"]
            if initial_delay and not self._wait_ms(initial_delay):
                return
            if self.stop_event.is_set():
                return

            # Improve short Event.wait() intervals for this active run only.
            if self.config["sequence"] or self.config["action"] == "tap" or self.config["limit_mode"] == "duration":
                self.timer_resolution_requested = winmm.timeBeginPeriod(1) == 0

            self.events.put(("worker_started", self))
            duration_deadline = None
            if self.config["limit_mode"] == "duration":
                duration_deadline = time.perf_counter() + self.config["limit_value"] / 1000.0

            if self.config["sequence"]:
                self._run_sequence(duration_deadline)
            elif self.config["action"] == "hold":
                if self._can_run(duration_deadline):
                    identity = self._target_identity()
                    self._press(identity, self.config["position"])
                    self.held_input = identity
                    if duration_deadline is None:
                        self.stop_event.wait()
                    else:
                        self._wait_until(duration_deadline)
            else:
                self._run_taps(duration_deadline)
        except Exception as caught:
            error = caught
        finally:
            if self.held_input is not None:
                try:
                    self._release(self.held_input)
                except Exception as caught:
                    if error is None:
                        error = caught
                self.held_input = None
            if self.timer_resolution_requested:
                try:
                    result = winmm.timeEndPeriod(1)
                    if result != 0 and error is None:
                        error = OSError(f"timeEndPeriod failed with code {result}")
                except Exception as caught:
                    if error is None:
                        error = caught
            self.error = error
            self.events.put(("worker_finished", self, error))

    def _can_run(self, duration_deadline):
        return (
            not self.stop_event.is_set()
            and (duration_deadline is None or time.perf_counter() < duration_deadline)
        )

    def _wait_ms(self, milliseconds, duration_deadline=None):
        deadline = time.perf_counter() + milliseconds / 1000.0
        return self._wait_until(deadline, duration_deadline)

    def _wait_until(self, deadline, duration_deadline=None):
        while True:
            if self.stop_event.is_set():
                return False
            now = time.perf_counter()
            if duration_deadline is not None and now >= duration_deadline:
                return False
            remaining = deadline - now
            if remaining <= 0:
                return True
            if duration_deadline is not None:
                remaining = min(remaining, duration_deadline - now)
            if self.stop_event.wait(remaining):
                return False

    def _target_identity(self):
        if self.config["target"] == "mouse":
            return ("mouse", self.config["button"])
        return ("keyboard", self.config["vk"])

    @staticmethod
    def _press(identity, position=None):
        target, value = identity
        if target == "mouse":
            if position is not None and not set_physical_cursor_pos(*position):
                raise ctypes.WinError(ctypes.get_last_error())
            flags = {
                "left": MOUSEEVENTF_LEFTDOWN,
                "right": MOUSEEVENTF_RIGHTDOWN,
                "middle": MOUSEEVENTF_MIDDLEDOWN,
            }
            send_mouse(flags[value])
        else:
            send_key(value)

    @staticmethod
    def _release(identity):
        target, value = identity
        if target == "mouse":
            flags = {
                "left": MOUSEEVENTF_LEFTUP,
                "right": MOUSEEVENTF_RIGHTUP,
                "middle": MOUSEEVENTF_MIDDLEUP,
            }
            send_mouse(flags[value])
        else:
            send_key(value, key_up=True)

    def _tap(self, identity, position=None):
        self._press(identity, position)
        self.held_input = identity
        self._release(identity)
        self.held_input = None

    def _run_taps(self, duration_deadline):
        count = 0
        identity = self._target_identity()
        position = self.config["position"]
        next_deadline = None
        while self._can_run(duration_deadline):
            if next_deadline is not None and not self._wait_until(next_deadline, duration_deadline):
                return
            if not self._can_run(duration_deadline):
                return
            self._tap(identity, position)
            count += 1
            if self.config["limit_mode"] == "count" and count >= self.config["limit_value"]:
                return
            variable, fixed, minimum, maximum = self._interval_snapshot()
            if variable:
                interval = random.randint(minimum, maximum)
            else:
                interval = fixed
            now = time.perf_counter()
            interval_seconds = interval / 1000.0
            if next_deadline is None:
                next_deadline = now
            next_deadline += interval_seconds
            # Skip overdue slots instead of creating a catch-up burst.
            if next_deadline <= now:
                next_deadline = now + interval_seconds

    def _run_sequence(self, duration_deadline):
        steps = self.config["steps"]
        index = 0
        cycles = 0
        while self._can_run(duration_deadline):
            step = steps[index]
            identity = (
                ("mouse", step["button"])
                if step["kind"] == "mouse"
                else ("keyboard", step["vk"])
            )
            self._press(identity, step["position"])
            self.held_input = identity
            hold_ms = step["hold_ms"]
            if hold_ms and not self._wait_ms(hold_ms, duration_deadline):
                return
            self._release(identity)
            self.held_input = None

            completed_cycle = index == len(steps) - 1
            if completed_cycle and self.config["limit_mode"] == "count":
                cycles += 1
                if cycles >= self.config["limit_value"]:
                    return

            if step["variable_pause"]:
                pause_ms = random.randint(step["pause_min_ms"], step["pause_max_ms"])
            else:
                pause_ms = step["pause_ms"]
            if not self._wait_ms(max(1, pause_ms), duration_deadline):
                return
            index = (index + 1) % len(steps)


def key_label(vk: int) -> str:
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    names = {
        0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x1B: "Esc", 0x20: "Space",
        0x21: "Page Up", 0x22: "Page Down", 0x23: "End", 0x24: "Home",
        0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down", 0x2D: "Insert",
        0x2E: "Delete", 0x60: "Num 0", 0x61: "Num 1", 0x62: "Num 2", 0x63: "Num 3",
        0x64: "Num 4", 0x65: "Num 5", 0x66: "Num 6", 0x67: "Num 7", 0x68: "Num 8",
        0x69: "Num 9", 0x6A: "Num *", 0x6B: "Num +", 0x6D: "Num -", 0x6E: "Num .",
        0x6F: "Num /", 0x90: "Num Lock", 0x91: "Scroll Lock",
    }
    return names.get(vk, f"Key {vk:02X}")


LANGUAGE_NAMES = {
    "en": "English", "it": "Italiano", "es": "Español", "fr": "Français",
    "de": "Deutsch", "pt": "Português", "zh": "简体中文", "ja": "日本語",
    "ru": "Русский", "hi": "हिन्दी",
}

TEXT = {
    "en": {
        "title": "Auto Clicker", "subtitle": "Mouse & keyboard repeater",
        "repeat": "Repeat", "target": "What to repeat", "mouse": "Mouse", "keyboard": "Keyboard",
        "button": "Mouse button", "left": "Left", "right": "Right", "middle": "Middle",
        "key": "Keyboard key", "capture": "Set key", "capture_key": "Press any key",
        "action": "Action", "tap": "Repeat presses", "hold": "Hold down",
        "interval": "Interval (ms)", "hotkey": "Start / stop hotkey", "set_hotkey": "Set hotkey",
        "variable": "Variable", "min": "Min", "max": "Max",
        "capture_hotkey": "Press a key", "language": "Language",
        "ready": "Ready — press {} to start", "running": "Running — press {} to stop",
        "starting": "Waiting {} ms before start — press {} to cancel",
        "bad_interval": "Use values from 1 to 3,600,000 ms; the maximum must be at least the minimum.",
        "start_delay": "Initial delay (ms)", "bad_delay": "Enter a start delay from 0 to 3,600,000 milliseconds.",
        "send_error": "Input could not be sent. Repetition has been stopped.\n\n{}",
        "capture_hint": "Press a key to assign it. Escape cancels.",
        "choose_position": "Choose position", "position_off": "Off", "position_on": "On",
        "pick_position": "Pick position", "position_none": "No position selected",
        "position_coords": "X: {}, Y: {}", "position_hint": "Click a point on screen. Escape cancels.",
        "position_required": "Choose a screen position first.",
        "position_error": "Could not start position selection.\n\n{}",
        "sequence": "Sequence", "edit_sequence": "Edit sequence", "sequence_editor": "Sequence editor",
        "sequence_hint": "Add steps below. Hold 0 ms for a tap; pause starts after release.",
        "step": "Step", "input": "Input", "hold_ms": "Hold (ms)", "pause_ms": "Pause after (ms)",
        "add_mouse_step": "Add mouse click", "add_key_step": "Add key press", "remove_step": "Remove",
        "move_up": "Up", "move_down": "Down", "apply_step": "Apply step", "done": "Done",
        "import_sequence": "Import", "export_sequence": "Export", "json_files": "JSON files", "all_files": "All files",
        "invalid_sequence_file": "This file is not a valid or supported sequence file.",
        "sequence_file_error": "Could not access the sequence file.\n\n{}",
        "empty_sequence": "Add at least one step before starting.",
        "bad_sequence_timing": "Hold and pause values must be 0 to 3,600,000 ms; each maximum must be at least its minimum.",
        "sequence_timing": "Sequence timing",
        "limit_run": "Limit run", "limit_presses": "Presses", "limit_cycles": "Cycles", "limit_duration": "Duration (ms)",
        "bad_limit": "Enter a limit from 1 to 3,600,000.",
        "pick_step_position": "Pick position", "step_position_none": "Follow cursor",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "Clear",
        "compact_mode": "Compact mode",
        "mini_mode": "Compact",
    },
    "it": {
        "title": "Auto Clicker", "subtitle": "Ripetitore mouse e tastiera",
        "repeat": "Ripeti", "target": "Cosa ripetere", "mouse": "Mouse", "keyboard": "Tastiera",
        "button": "Tasto del mouse", "left": "Sinistro", "right": "Destro", "middle": "Centrale",
        "key": "Tasto della tastiera", "capture": "Imposta tasto", "capture_key": "Premi un tasto",
        "action": "Azione", "tap": "Ripeti pressioni", "hold": "Tieni premuto",
        "interval": "Intervallo (ms)", "hotkey": "Tasto rapido avvia / ferma", "set_hotkey": "Imposta tasto",
        "variable": "Variabile", "min": "Min", "max": "Max",
        "capture_hotkey": "Premi un tasto", "language": "Lingua",
        "ready": "Pronto — premi {} per avviare", "running": "In esecuzione — premi {} per fermare",
        "starting": "Attesa di {} ms — premi {} per annullare",
        "bad_interval": "Usa valori da 1 a 3.600.000 ms; il massimo deve essere almeno pari al minimo.",
        "start_delay": "Ritardo iniziale (ms)", "bad_delay": "Inserisci un ritardo da 0 a 3.600.000 millisecondi.",
        "send_error": "Impossibile inviare l’input. La ripetizione è stata fermata.\n\n{}",
        "capture_hint": "Premi un tasto per assegnarlo. Esc annulla.",
        "choose_position": "Scegli posizione", "position_off": "Off", "position_on": "On",
        "pick_position": "Scegli punto", "position_none": "Nessuna posizione",
        "position_coords": "X: {}, Y: {}", "position_hint": "Clicca un punto sullo schermo. Esc annulla.",
        "position_required": "Scegli prima un punto sullo schermo.",
        "position_error": "Impossibile avviare la selezione della posizione.\n\n{}",
        "sequence": "Sequenza", "edit_sequence": "Modifica sequenza", "sequence_editor": "Editor sequenza",
        "sequence_hint": "Aggiungi i passaggi. Durata 0 ms = tocco; la pausa parte dopo il rilascio.",
        "step": "Passo", "input": "Input", "hold_ms": "Durata (ms)", "pause_ms": "Pausa dopo (ms)",
        "add_mouse_step": "Aggiungi clic", "add_key_step": "Aggiungi tasto", "remove_step": "Rimuovi",
        "move_up": "Su", "move_down": "Giù", "apply_step": "Applica passo", "done": "Fine",
        "import_sequence": "Importa", "export_sequence": "Esporta", "json_files": "File JSON", "all_files": "Tutti i file",
        "invalid_sequence_file": "Il file non è una sequenza valida o supportata.",
        "sequence_file_error": "Impossibile accedere al file della sequenza.\n\n{}",
        "empty_sequence": "Aggiungi almeno un passaggio prima di avviare.",
        "bad_sequence_timing": "Durate e pause devono essere da 0 a 3.600.000 ms; ogni massimo deve essere almeno pari al minimo.",
        "sequence_timing": "Tempi sequenza",
        "limit_run": "Limita esecuzione", "limit_presses": "Pressioni", "limit_cycles": "Cicli", "limit_duration": "Durata (ms)",
        "bad_limit": "Inserisci un limite da 1 a 3.600.000.",
        "pick_step_position": "Scegli posizione", "step_position_none": "Segui cursore",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "Rimuovi",
        "compact_mode": "Modalità compatta",
        "mini_mode": "Compatta",
    },
    "es": {
        "title": "Auto Clicker", "subtitle": "Repetidor de ratón y teclado",
        "repeat": "Repetir", "target": "Qué repetir", "mouse": "Ratón", "keyboard": "Teclado",
        "button": "Botón del ratón", "left": "Izquierdo", "right": "Derecho", "middle": "Central",
        "key": "Tecla", "capture": "Elegir tecla", "capture_key": "Pulsa una tecla",
        "action": "Acción", "tap": "Repetir pulsaciones", "hold": "Mantener pulsado",
        "interval": "Intervalo (ms)", "hotkey": "Tecla rápida: iniciar / parar", "set_hotkey": "Cambiar tecla",
        "variable": "Variable", "min": "Mín", "max": "Máx",
        "capture_hotkey": "Pulsa una tecla", "language": "Idioma",
        "ready": "Listo — pulsa {} para iniciar", "running": "Activo — pulsa {} para parar",
        "starting": "Espera de {} ms — pulsa {} para cancelar",
        "bad_interval": "Usa valores de 1 a 3.600.000 ms; el máximo debe ser igual o mayor que el mínimo.",
        "start_delay": "Retraso inicial (ms)", "bad_delay": "Introduce un retraso de 0 a 3.600.000 milisegundos.",
        "send_error": "No se pudo enviar la entrada. Se detuvo la repetición.\n\n{}",
        "capture_hint": "Pulsa una tecla para asignarla. Esc cancela.",
        "choose_position": "Elegir posición", "position_off": "Desactivado", "position_on": "Activado",
        "pick_position": "Elegir punto", "position_none": "Sin seleccionar",
        "position_coords": "X: {}, Y: {}", "position_hint": "Haz clic en un punto de la pantalla. Esc cancela.",
        "position_required": "Elige primero un punto de la pantalla.",
        "position_error": "No se pudo iniciar la selección de posición.\n\n{}",
        "sequence": "Secuencia", "edit_sequence": "Editar secuencia", "sequence_editor": "Editor de secuencia",
        "sequence_hint": "Añade pasos. Duración 0 ms = toque; la pausa empieza tras soltar.",
        "step": "Paso", "input": "Entrada", "hold_ms": "Duración (ms)", "pause_ms": "Pausa después (ms)",
        "add_mouse_step": "Añadir clic", "add_key_step": "Añadir tecla", "remove_step": "Eliminar",
        "move_up": "Subir", "move_down": "Bajar", "apply_step": "Aplicar paso", "done": "Listo",
        "import_sequence": "Importar", "export_sequence": "Exportar", "json_files": "Archivos JSON", "all_files": "Todos los archivos",
        "invalid_sequence_file": "El archivo no es una secuencia válida o compatible.",
        "sequence_file_error": "No se pudo acceder al archivo de secuencia.\n\n{}",
        "empty_sequence": "Añade al menos un paso antes de iniciar.",
        "bad_sequence_timing": "Las duraciones y pausas deben ser de 0 a 3.600.000 ms; cada máximo debe ser igual o mayor que su mínimo.",
        "sequence_timing": "Tiempos de secuencia",
        "limit_run": "Limitar ejecución", "limit_presses": "Pulsaciones", "limit_cycles": "Ciclos", "limit_duration": "Duración (ms)",
        "bad_limit": "Introduce un límite de 1 a 3.600.000.",
        "pick_step_position": "Elegir posición", "step_position_none": "Seguir cursor",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "Quitar",
        "compact_mode": "Modo compacto",
        "mini_mode": "Compacto",
    },
    "fr": {
        "title": "Auto Clicker", "subtitle": "Répétition souris et clavier",
        "repeat": "Répéter", "target": "Élément à répéter", "mouse": "Souris", "keyboard": "Clavier",
        "button": "Bouton de souris", "left": "Gauche", "right": "Droit", "middle": "Central",
        "key": "Touche du clavier", "capture": "Choisir une touche", "capture_key": "Appuyez sur une touche",
        "action": "Action", "tap": "Répéter les pressions", "hold": "Maintenir enfoncé",
        "interval": "Intervalle (ms)", "hotkey": "Raccourci démarrer / arrêter", "set_hotkey": "Choisir le raccourci",
        "variable": "Variable", "min": "Min", "max": "Max",
        "capture_hotkey": "Appuyez sur une touche", "language": "Langue",
        "ready": "Prêt — appuyez sur {} pour démarrer", "running": "Actif — appuyez sur {} pour arrêter",
        "starting": "Attente de {} ms — {} pour annuler",
        "bad_interval": "Utilisez des valeurs de 1 à 3 600 000 ms ; le maximum doit être au moins égal au minimum.",
        "start_delay": "Délai initial (ms)", "bad_delay": "Saisissez un délai de 0 à 3 600 000 millisecondes.",
        "send_error": "Impossible d’envoyer l’entrée. La répétition a été arrêtée.\n\n{}",
        "capture_hint": "Appuyez sur une touche pour l’assigner. Échap annule.",
        "choose_position": "Choisir une position", "position_off": "Désactivé", "position_on": "Activé",
        "pick_position": "Choisir un point", "position_none": "Non sélectionnée",
        "position_coords": "X : {}, Y : {}", "position_hint": "Cliquez sur un point à l’écran. Échap annule.",
        "position_required": "Choisissez d’abord un point à l’écran.",
        "position_error": "Impossible de démarrer la sélection de position.\n\n{}",
        "sequence": "Séquence", "edit_sequence": "Modifier la séquence", "sequence_editor": "Éditeur de séquence",
        "sequence_hint": "Ajoutez des étapes. Durée 0 ms = clic bref ; la pause commence après le relâchement.",
        "step": "Étape", "input": "Entrée", "hold_ms": "Durée (ms)", "pause_ms": "Pause après (ms)",
        "add_mouse_step": "Ajouter un clic", "add_key_step": "Ajouter une touche", "remove_step": "Supprimer",
        "move_up": "Monter", "move_down": "Descendre", "apply_step": "Appliquer", "done": "Terminé",
        "import_sequence": "Importer", "export_sequence": "Exporter", "json_files": "Fichiers JSON", "all_files": "Tous les fichiers",
        "invalid_sequence_file": "Ce fichier de séquence est invalide ou non pris en charge.",
        "sequence_file_error": "Impossible d’accéder au fichier de séquence.\n\n{}",
        "empty_sequence": "Ajoutez au moins une étape avant de démarrer.",
        "bad_sequence_timing": "Les durées et pauses doivent être de 0 à 3 600 000 ms ; chaque maximum doit être au moins égal à son minimum.",
        "sequence_timing": "Temporisation de la séquence",
        "limit_run": "Limiter l’exécution", "limit_presses": "Pressions", "limit_cycles": "Cycles", "limit_duration": "Durée (ms)",
        "bad_limit": "Saisissez une limite de 1 à 3 600 000.",
        "pick_step_position": "Choisir une position", "step_position_none": "Suivre le curseur",
        "step_position_coords": "X : {}, Y : {}",
        "clear_position": "Effacer",
        "compact_mode": "Mode compact",
        "mini_mode": "Compact",
    },
    "de": {
        "title": "Auto Clicker", "subtitle": "Maus- und Tastaturwiederholung",
        "repeat": "Wiederholen", "target": "Was wiederholen", "mouse": "Maus", "keyboard": "Tastatur",
        "button": "Maustaste", "left": "Links", "right": "Rechts", "middle": "Mitte",
        "key": "Tastaturtaste", "capture": "Taste festlegen", "capture_key": "Taste drücken",
        "action": "Aktion", "tap": "Tastendrücke wiederholen", "hold": "Gedrückt halten",
        "interval": "Intervall (ms)", "hotkey": "Start-/Stopp-Taste", "set_hotkey": "Taste festlegen",
        "variable": "Variabel", "min": "Min", "max": "Max",
        "capture_hotkey": "Taste drücken", "language": "Sprache",
        "ready": "Bereit — {} zum Starten drücken", "running": "Aktiv — {} zum Stoppen drücken",
        "starting": "Warte {} ms — {} zum Abbrechen drücken",
        "bad_interval": "Werte von 1 bis 3.600.000 ms eingeben; das Maximum muss mindestens dem Minimum entsprechen.",
        "start_delay": "Startverzögerung (ms)", "bad_delay": "Gib eine Verzögerung von 0 bis 3.600.000 Millisekunden ein.",
        "send_error": "Eingabe konnte nicht gesendet werden. Wiederholung wurde gestoppt.\n\n{}",
        "capture_hint": "Drücke eine Taste zum Zuweisen. Esc bricht ab.",
        "choose_position": "Position wählen", "position_off": "Aus", "position_on": "An",
        "pick_position": "Punkt wählen", "position_none": "Nicht ausgewählt",
        "position_coords": "X: {}, Y: {}", "position_hint": "Klicke einen Punkt auf dem Bildschirm. Esc bricht ab.",
        "position_required": "Wähle zuerst einen Punkt auf dem Bildschirm.",
        "position_error": "Die Positionsauswahl konnte nicht gestartet werden.\n\n{}",
        "sequence": "Sequenz", "edit_sequence": "Sequenz bearbeiten", "sequence_editor": "Sequenzeditor",
        "sequence_hint": "Schritte hinzufügen. 0 ms Dauer = kurzer Tastendruck; die Pause beginnt nach dem Loslassen.",
        "step": "Schritt", "input": "Eingabe", "hold_ms": "Dauer (ms)", "pause_ms": "Pause danach (ms)",
        "add_mouse_step": "Mausklick hinzufügen", "add_key_step": "Taste hinzufügen", "remove_step": "Entfernen",
        "move_up": "Nach oben", "move_down": "Nach unten", "apply_step": "Übernehmen", "done": "Fertig",
        "import_sequence": "Importieren", "export_sequence": "Exportieren", "json_files": "JSON-Dateien", "all_files": "Alle Dateien",
        "invalid_sequence_file": "Die Sequenzdatei ist ungültig oder wird nicht unterstützt.",
        "sequence_file_error": "Zugriff auf die Sequenzdatei nicht möglich.\n\n{}",
        "empty_sequence": "Füge vor dem Start mindestens einen Schritt hinzu.",
        "bad_sequence_timing": "Dauer und Pausen müssen 0 bis 3.600.000 ms betragen; jedes Maximum muss mindestens dem Minimum entsprechen.",
        "sequence_timing": "Sequenzzeiten",
        "limit_run": "Ausführung begrenzen", "limit_presses": "Tastendrücke", "limit_cycles": "Zyklen", "limit_duration": "Dauer (ms)",
        "bad_limit": "Gib einen Grenzwert von 1 bis 3.600.000 ein.",
        "pick_step_position": "Position wählen", "step_position_none": "Cursor folgen",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "Entfernen",
        "compact_mode": "Kompaktmodus",
        "mini_mode": "Kompakt",
    },
    "pt": {
        "title": "Auto Clicker", "subtitle": "Repetidor de mouse e teclado",
        "repeat": "Repetir", "target": "O que repetir", "mouse": "Mouse", "keyboard": "Teclado",
        "button": "Botão do mouse", "left": "Esquerdo", "right": "Direito", "middle": "Central",
        "key": "Tecla", "capture": "Escolher tecla", "capture_key": "Pressione uma tecla",
        "action": "Ação", "tap": "Repetir pressionamentos", "hold": "Manter pressionado",
        "interval": "Intervalo (ms)", "hotkey": "Atalho iniciar / parar", "set_hotkey": "Alterar atalho",
        "variable": "Variável", "min": "Mín", "max": "Máx",
        "capture_hotkey": "Pressione uma tecla", "language": "Idioma",
        "ready": "Pronto — pressione {} para iniciar", "running": "Ativo — pressione {} para parar",
        "starting": "Aguardando {} ms — pressione {} para cancelar",
        "bad_interval": "Use valores de 1 a 3.600.000 ms; o máximo deve ser igual ou maior que o mínimo.",
        "start_delay": "Atraso inicial (ms)", "bad_delay": "Digite um atraso de 0 a 3.600.000 milissegundos.",
        "send_error": "Não foi possível enviar a entrada. A repetição foi interrompida.\n\n{}",
        "capture_hint": "Pressione uma tecla para atribuí-la. Esc cancela.",
        "choose_position": "Escolher posição", "position_off": "Desligado", "position_on": "Ligado",
        "pick_position": "Escolher ponto", "position_none": "Nenhuma posição",
        "position_coords": "X: {}, Y: {}", "position_hint": "Clique em um ponto da tela. Esc cancela.",
        "position_required": "Escolha primeiro um ponto na tela.",
        "position_error": "Não foi possível iniciar a seleção da posição.\n\n{}",
        "sequence": "Sequência", "edit_sequence": "Editar sequência", "sequence_editor": "Editor de sequência",
        "sequence_hint": "Adicione etapas. Duração 0 ms = toque; a pausa começa após soltar.",
        "step": "Etapa", "input": "Entrada", "hold_ms": "Duração (ms)", "pause_ms": "Pausa depois (ms)",
        "add_mouse_step": "Adicionar clique", "add_key_step": "Adicionar tecla", "remove_step": "Remover",
        "move_up": "Mover para cima", "move_down": "Mover para baixo", "apply_step": "Aplicar etapa", "done": "Concluir",
        "import_sequence": "Importar", "export_sequence": "Exportar", "json_files": "Arquivos JSON", "all_files": "Todos os arquivos",
        "invalid_sequence_file": "O arquivo não é uma sequência válida ou compatível.",
        "sequence_file_error": "Não foi possível acessar o arquivo da sequência.\n\n{}",
        "empty_sequence": "Adicione pelo menos uma etapa antes de iniciar.",
        "bad_sequence_timing": "Durações e pausas devem ser de 0 a 3.600.000 ms; cada máximo deve ser igual ou maior que o mínimo.",
        "sequence_timing": "Tempos da sequência",
        "limit_run": "Limitar execução", "limit_presses": "Pressionamentos", "limit_cycles": "Ciclos", "limit_duration": "Duração (ms)",
        "bad_limit": "Digite um limite de 1 a 3.600.000.",
        "pick_step_position": "Escolher posição", "step_position_none": "Seguir cursor",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "Limpar",
        "compact_mode": "Modo compacto",
        "mini_mode": "Compacto",
    },
    "zh": {
        "title": "Auto Clicker", "subtitle": "鼠标和键盘连发工具",
        "repeat": "重复", "target": "重复内容", "mouse": "鼠标", "keyboard": "键盘",
        "button": "鼠标按键", "left": "左键", "right": "右键", "middle": "中键",
        "key": "键盘按键", "capture": "设置按键", "capture_key": "请按任意键",
        "action": "操作", "tap": "重复按下", "hold": "按住不放",
        "interval": "间隔（毫秒）", "hotkey": "启动/停止快捷键", "set_hotkey": "设置快捷键",
        "variable": "范围", "min": "最小", "max": "最大",
        "capture_hotkey": "请按一个键", "language": "语言",
        "ready": "就绪 — 按 {} 开始", "running": "正在运行 — 按 {} 停止",
        "starting": "等待中（{} 毫秒）— 按 {} 取消",
        "bad_interval": "请输入 1 到 3,600,000 毫秒；最大值不能小于最小值。",
        "start_delay": "启动延迟（毫秒）", "bad_delay": "请输入 0 到 3,600,000 毫秒的启动延迟。",
        "send_error": "无法发送输入。重复操作已停止。\n\n{}",
        "capture_hint": "按一个键进行设置。按 Esc 取消。",
        "choose_position": "选择位置", "position_off": "关", "position_on": "开",
        "pick_position": "选择点", "position_none": "未选择位置",
        "position_coords": "X: {}, Y: {}", "position_hint": "点击屏幕上的一个点。按 Esc 取消。",
        "position_required": "请先在屏幕上选择一个点。",
        "position_error": "无法开始选择屏幕位置。\n\n{}",
        "sequence": "序列", "edit_sequence": "编辑序列", "sequence_editor": "序列编辑器",
        "sequence_hint": "添加步骤。持续时间为 0 毫秒表示轻按；暂停从松开后开始。",
        "step": "步骤", "input": "输入", "hold_ms": "按住（毫秒）", "pause_ms": "之后暂停（毫秒）",
        "add_mouse_step": "添加鼠标点击", "add_key_step": "添加按键", "remove_step": "删除",
        "move_up": "上移", "move_down": "下移", "apply_step": "应用步骤", "done": "完成",
        "import_sequence": "导入", "export_sequence": "导出", "json_files": "JSON 文件", "all_files": "所有文件",
        "invalid_sequence_file": "此序列文件无效或不受支持。",
        "sequence_file_error": "无法访问序列文件。\n\n{}",
        "empty_sequence": "开始前请至少添加一个步骤。",
        "bad_sequence_timing": "持续时间和暂停须为 0 到 3,600,000 毫秒；最大值不能小于最小值。",
        "sequence_timing": "序列间隔",
        "limit_run": "限制运行", "limit_presses": "按键次数", "limit_cycles": "循环次数", "limit_duration": "时长（毫秒）",
        "bad_limit": "请输入 1 到 3,600,000 之间的限制值。",
        "pick_step_position": "选择位置", "step_position_none": "跟随光标",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "清除",
        "compact_mode": "紧凑模式",
        "mini_mode": "紧凑",
    },
    "ja": {
        "title": "Auto Clicker", "subtitle": "マウス・キーボード連打ツール",
        "repeat": "繰り返し", "target": "繰り返す対象", "mouse": "マウス", "keyboard": "キーボード",
        "button": "マウスボタン", "left": "左", "right": "右", "middle": "中央",
        "key": "キーボードキー", "capture": "キーを設定", "capture_key": "キーを押す",
        "action": "操作", "tap": "連続入力", "hold": "押し続ける",
        "interval": "間隔（ms）", "hotkey": "開始／停止ホットキー", "set_hotkey": "ホットキー設定",
        "variable": "範囲", "min": "最小", "max": "最大",
        "capture_hotkey": "キーを押す", "language": "言語",
        "ready": "準備完了 — {} で開始", "running": "実行中 — {} で停止",
        "starting": "開始まで{}ミリ秒待機 — {}でキャンセル",
        "bad_interval": "1～3,600,000 ms の値を入力してください。最大値は最小値以上にしてください。",
        "start_delay": "開始前の待ち時間（ms）", "bad_delay": "0～3,600,000ミリ秒の待ち時間を入力してください。",
        "send_error": "入力を送信できませんでした。繰り返しを停止しました。\n\n{}",
        "capture_hint": "割り当てるキーを押してください。Escでキャンセルします。",
        "choose_position": "位置を選択", "position_off": "オフ", "position_on": "オン",
        "pick_position": "位置を指定", "position_none": "未選択",
        "position_coords": "X: {}, Y: {}", "position_hint": "画面上の点をクリックしてください。Escでキャンセルします。",
        "position_required": "先に画面上の点を選択してください。",
        "position_error": "画面上の位置を選択できませんでした。\n\n{}",
        "sequence": "シーケンス", "edit_sequence": "シーケンスを編集", "sequence_editor": "シーケンス編集",
        "sequence_hint": "ステップを追加します。長押し0msは短押し、待機はキーを離した後に始まります。",
        "step": "ステップ", "input": "入力", "hold_ms": "長押し（ms）", "pause_ms": "後の待機（ms）",
        "add_mouse_step": "クリックを追加", "add_key_step": "キーを追加", "remove_step": "削除",
        "move_up": "上へ", "move_down": "下へ", "apply_step": "適用", "done": "完了",
        "import_sequence": "インポート", "export_sequence": "エクスポート", "json_files": "JSON ファイル", "all_files": "すべてのファイル",
        "invalid_sequence_file": "シーケンスファイルが無効か、対応していません。",
        "sequence_file_error": "シーケンスファイルにアクセスできません。\n\n{}",
        "empty_sequence": "開始する前にステップを1つ以上追加してください。",
        "bad_sequence_timing": "長押し時間と待機時間は0～3,600,000 msです。最大値は最小値以上にしてください。",
        "sequence_timing": "シーケンスのタイミング",
        "limit_run": "実行を制限", "limit_presses": "押下回数", "limit_cycles": "サイクル数", "limit_duration": "実行時間（ms）",
        "bad_limit": "1～3,600,000 の制限値を入力してください。",
        "pick_step_position": "位置を指定", "step_position_none": "カーソルに追従",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "クリア",
        "compact_mode": "コンパクトモード",
        "mini_mode": "コンパクト",
    },
    "ru": {
        "title": "Auto Clicker", "subtitle": "Повтор мыши и клавиатуры",
        "repeat": "Повтор", "target": "Что повторять", "mouse": "Мышь", "keyboard": "Клавиатура",
        "button": "Кнопка мыши", "left": "Левая", "right": "Правая", "middle": "Средняя",
        "key": "Клавиша", "capture": "Выбрать клавишу", "capture_key": "Нажмите клавишу",
        "action": "Действие", "tap": "Повторять нажатия", "hold": "Удерживать",
        "interval": "Интервал (мс)", "hotkey": "Клавиша запуска / остановки", "set_hotkey": "Задать клавишу",
        "variable": "Диапазон", "min": "Мин", "max": "Макс",
        "capture_hotkey": "Нажмите клавишу", "language": "Язык",
        "ready": "Готово — нажмите {} для запуска", "running": "Работа — нажмите {} для остановки",
        "starting": "Ожидание {} мс — нажмите {}, чтобы отменить",
        "bad_interval": "Введите значения от 1 до 3 600 000 мс; максимум не может быть меньше минимума.",
        "start_delay": "Задержка запуска (мс)", "bad_delay": "Введите задержку от 0 до 3 600 000 мс.",
        "send_error": "Не удалось отправить ввод. Повтор остановлен.\n\n{}",
        "capture_hint": "Нажмите клавишу для назначения. Esc отменяет.",
        "choose_position": "Выбрать позицию", "position_off": "Выкл.", "position_on": "Вкл.",
        "pick_position": "Выбрать точку", "position_none": "Не выбрана",
        "position_coords": "X: {}, Y: {}", "position_hint": "Щёлкните точку на экране. Esc отменяет.",
        "position_required": "Сначала выберите точку на экране.",
        "position_error": "Не удалось начать выбор позиции на экране.\n\n{}",
        "sequence": "Последовательность", "edit_sequence": "Изменить последовательность", "sequence_editor": "Редактор последовательности",
        "sequence_hint": "Добавьте шаги. Длительность 0 мс = короткое нажатие; пауза начинается после отпускания.",
        "step": "Шаг", "input": "Ввод", "hold_ms": "Длительность (мс)", "pause_ms": "Пауза после (мс)",
        "add_mouse_step": "Добавить клик", "add_key_step": "Добавить клавишу", "remove_step": "Удалить",
        "move_up": "Вверх", "move_down": "Вниз", "apply_step": "Применить", "done": "Готово",
        "import_sequence": "Импорт", "export_sequence": "Экспорт", "json_files": "Файлы JSON", "all_files": "Все файлы",
        "invalid_sequence_file": "Файл последовательности недействителен или не поддерживается.",
        "sequence_file_error": "Не удалось получить доступ к файлу последовательности.\n\n{}",
        "empty_sequence": "Добавьте хотя бы один шаг перед запуском.",
        "bad_sequence_timing": "Длительность и пауза должны быть от 0 до 3 600 000 мс; максимум не может быть меньше минимума.",
        "sequence_timing": "Время последовательности",
        "limit_run": "Ограничить выполнение", "limit_presses": "Нажатия", "limit_cycles": "Циклы", "limit_duration": "Длительность (мс)",
        "bad_limit": "Введите ограничение от 1 до 3 600 000.",
        "pick_step_position": "Выбрать позицию", "step_position_none": "Следовать за курсором",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "Очистить",
        "compact_mode": "Компактный режим",
        "mini_mode": "Компакт",
    },
    "hi": {
        "title": "Auto Clicker", "subtitle": "माउस और कीबोर्ड रिपीटर",
        "repeat": "दोहराएँ", "target": "क्या दोहराएँ", "mouse": "माउस", "keyboard": "कीबोर्ड",
        "button": "माउस बटन", "left": "बायाँ", "right": "दायाँ", "middle": "बीच का",
        "key": "कीबोर्ड कुंजी", "capture": "कुंजी चुनें", "capture_key": "कोई कुंजी दबाएँ",
        "action": "क्रिया", "tap": "बार-बार दबाएँ", "hold": "दबाकर रखें",
        "interval": "अंतराल (ms)", "hotkey": "शुरू / बंद करने की कुंजी", "set_hotkey": "कुंजी बदलें",
        "variable": "सीमा", "min": "न्यूनतम", "max": "अधिकतम",
        "capture_hotkey": "कोई कुंजी दबाएँ", "language": "भाषा",
        "ready": "तैयार — शुरू करने के लिए {} दबाएँ", "running": "चालू — रोकने के लिए {} दबाएँ",
        "starting": "{} मिलीसेकंड प्रतीक्षा — रद्द करने के लिए {} दबाएँ",
        "bad_interval": "1 से 3,600,000 ms के मान दें; अधिकतम मान न्यूनतम से कम नहीं होना चाहिए।",
        "start_delay": "शुरुआती विलंब (ms)", "bad_delay": "0 से 3,600,000 मिलीसेकंड का विलंब दर्ज करें।",
        "send_error": "इनपुट नहीं भेजा जा सका। दोहराव रोक दिया गया है।\n\n{}",
        "capture_hint": "कुंजी चुनने के लिए उसे दबाएँ। रद्द करने के लिए Esc दबाएँ।",
        "choose_position": "स्थिति चुनें", "position_off": "बंद", "position_on": "चालू",
        "pick_position": "बिंदु चुनें", "position_none": "कोई स्थिति नहीं चुनी",
        "position_coords": "X: {}, Y: {}", "position_hint": "स्क्रीन पर किसी बिंदु पर क्लिक करें। Esc रद्द करता है।",
        "position_required": "पहले स्क्रीन पर कोई बिंदु चुनें।",
        "position_error": "स्क्रीन की स्थिति चुनना शुरू नहीं हो सका।\n\n{}",
        "sequence": "क्रम", "edit_sequence": "क्रम संपादित करें", "sequence_editor": "क्रम संपादक",
        "sequence_hint": "चरण जोड़ें। 0 ms अवधि का अर्थ छोटा दबाव है; विराम छोड़ने के बाद शुरू होता है।",
        "step": "चरण", "input": "इनपुट", "hold_ms": "दबाव अवधि (ms)", "pause_ms": "बाद का विराम (ms)",
        "add_mouse_step": "माउस क्लिक जोड़ें", "add_key_step": "कुंजी जोड़ें", "remove_step": "हटाएँ",
        "move_up": "ऊपर", "move_down": "नीचे", "apply_step": "लागू करें", "done": "हो गया",
        "import_sequence": "आयात", "export_sequence": "निर्यात", "json_files": "JSON फ़ाइलें", "all_files": "सभी फ़ाइलें",
        "invalid_sequence_file": "यह मान्य या समर्थित क्रम फ़ाइल नहीं है।",
        "sequence_file_error": "क्रम फ़ाइल तक पहुँचा नहीं जा सका।\n\n{}",
        "empty_sequence": "शुरू करने से पहले कम से कम एक चरण जोड़ें।",
        "bad_sequence_timing": "अवधि और विराम 0 से 3,600,000 ms तक हों; अधिकतम मान न्यूनतम से कम नहीं होना चाहिए।",
        "sequence_timing": "क्रम का समय",
        "limit_run": "चलने की सीमा", "limit_presses": "दबाव", "limit_cycles": "चक्र", "limit_duration": "अवधि (ms)",
        "bad_limit": "1 से 3,600,000 तक की सीमा दर्ज करें।",
        "pick_step_position": "स्थिति चुनें", "step_position_none": "कर्सर का अनुसरण करें",
        "step_position_coords": "X: {}, Y: {}",
        "clear_position": "हटाएँ",
        "compact_mode": "कॉम्पैक्ट मोड",
        "mini_mode": "कॉम्पैक्ट",
    },
}


class KeyboardHook:
    """Low-level keyboard hook, isolated on a message-pumping daemon thread."""

    def __init__(self, on_key):
        self.on_key = on_key
        self.ready = threading.Event()
        self.thread_id = 0
        self.hook = None
        self.suppress_escape_up = False
        self.callback = HOOKPROC(self._callback)
        self.thread = threading.Thread(target=self._run, name="Auto Clicker keyboard hook", daemon=True)
        self.thread.start()
        if not self.ready.wait(3):
            raise RuntimeError("The global keyboard listener could not start.")
        if not self.hook:
            raise ctypes.WinError(ctypes.get_last_error(), "The global keyboard listener could not be installed.")

    def _callback(self, code, message, data):
        if code >= 0 and message in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
            info = ctypes.cast(data, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if not info.flags & 0x10:  # Ignore SendInput events generated by this app.
                vk = int(info.vkCode)
                is_down = message in (WM_KEYDOWN, WM_SYSKEYDOWN)
                suppress = self.on_key(vk, is_down)
                if vk == 0x1B and self.suppress_escape_up:
                    if not is_down:
                        self.suppress_escape_up = False
                    return 1
                if suppress:
                    if vk == 0x1B and is_down:
                        self.suppress_escape_up = True
                    return 1
        return user32.CallNextHookEx(self.hook, code, message, data)

    def _run(self):
        self.thread_id = int(kernel32.GetCurrentThreadId())
        self.hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.callback, kernel32.GetModuleHandleW(None), 0)
        self.ready.set()
        if not self.hook:
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(self.hook)
            self.hook = None

    def close(self):
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
            self.thread.join(timeout=1)


class MousePositionHook:
    """Consumes one physical left click and reports its screen coordinates."""

    def __init__(self, on_position):
        self.on_position = on_position
        self.ready = threading.Event()
        self.thread_id = 0
        self.hook = None
        self.pending_point = None
        self.swallow_left_up = False
        self.callback = HOOKPROC(self._callback)
        self.thread = threading.Thread(target=self._run, name="Auto Clicker position hook", daemon=True)
        self.thread.start()
        if not self.ready.wait(3):
            raise RuntimeError("The screen position listener could not start.")
        if not self.hook:
            raise ctypes.WinError(ctypes.get_last_error(), "The screen position listener could not be installed.")

    def _callback(self, code, message, data):
        if code >= 0 and message in (WM_LBUTTONDOWN, WM_LBUTTONUP):
            info = ctypes.cast(data, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not info.flags & LLMHF_INJECTED:
                if message == WM_LBUTTONDOWN and not self.swallow_left_up:
                    self.pending_point = (int(info.pt.x), int(info.pt.y))
                    self.swallow_left_up = True
                    return 1
                if message == WM_LBUTTONUP and self.swallow_left_up:
                    self.swallow_left_up = False
                    point = self.pending_point
                    self.pending_point = None
                    if point is not None:
                        self.on_position(*point)
                    return 1
        return user32.CallNextHookEx(self.hook, code, message, data)

    def _run(self):
        self.thread_id = int(kernel32.GetCurrentThreadId())
        self.hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self.callback, kernel32.GetModuleHandleW(None), 0)
        self.ready.set()
        if not self.hook:
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(self.hook)
            self.hook = None

    def close(self):
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
            self.thread.join(timeout=1)


class AutoClicker:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.language = tk.StringVar(value="en")
        self.language_display = tk.StringVar(value=LANGUAGE_NAMES["en"])
        self.target = tk.StringVar(value="mouse")
        self.target_display = tk.StringVar(value="Mouse")
        self.mouse_button = tk.StringVar(value="left")
        self.button_display = tk.StringVar(value="Left")
        self.action = tk.StringVar(value="tap")
        self.action_display = tk.StringVar(value="Repeat presses")
        self.interval = tk.StringVar(value="100")
        self.variable_interval = tk.BooleanVar(value=False)
        self.interval_min = tk.StringVar(value="100")
        self.interval_max = tk.StringVar(value="100")
        self.interval_range_initialized = False
        self.start_delay = tk.StringVar(value="0")
        self.limit_enabled = tk.BooleanVar(value=False)
        self.limit_mode = tk.StringVar(value="count")
        self.limit_mode_display = tk.StringVar(value="")
        self.limit_value = tk.StringVar(value="10")
        self.compact_view = tk.BooleanVar(value=False)
        self.compact_saved_modes = None
        self.status = tk.StringVar(value="")
        self.sequence_enabled = False
        self.sequence_steps: list[dict] = []
        self.sequence_editor = None
        self.sequence_selected_index = None
        self.sequence_capture_index = None
        self.position_capture_index = None
        self.sequence_position_display = tk.StringVar(value="")
        self.sequence_button_display = tk.StringVar(value="Left")
        self.sequence_hold = tk.StringVar(value="0")
        self.sequence_pause = tk.StringVar(value="100")
        self.sequence_pause_max = tk.StringVar(value="100")
        self.sequence_pause_variable = tk.BooleanVar(value=False)
        self.position_enabled = False
        self.position_coordinates = None
        self.position_picker = False
        self.position_capture_requested = threading.Event()
        self.position_hook = None
        self.position_timeout = None
        self.hotkey_vk = 0x75  # F6
        self.target_vk = 0x20  # Space
        self.capture_kind = None
        self.down_keys: set[int] = set()
        self.active = False
        self.closing = False
        self.pending_delay_ms = 0
        self.run_worker = None
        self.capture_timeout = None
        self.incoming_events: queue.Queue = queue.Queue()

        self.interval.trace_add("write", self._interval_values_changed)
        self.interval_min.trace_add("write", self._interval_values_changed)
        self.interval_max.trace_add("write", self._interval_values_changed)
        self.variable_interval.trace_add("write", self._interval_values_changed)

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.hook = KeyboardHook(self._keyboard_event)
        self.root.after(25, self._drain_events)
        self._refresh_language()
        self._refresh_target()
        atexit.register(self._emergency_release)

    def t(self, key: str) -> str:
        return TEXT[self.language.get()][key]

    def _build_ui(self):
        self.root.title("Auto Clicker")
        self.root.geometry("430x588")
        self.root.resizable(False, False)
        self.root.configure(bg="#f4f6fb")

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background="#f4f6fb")
        style.configure("Card.TFrame", background="#ffffff")
        style.configure("TLabel", background="#f4f6fb", foreground="#172033", font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#ffffff", foreground="#172033", font=("Segoe UI", 10))
        style.configure("Card.Sub.TLabel", background="#ffffff", foreground="#63708a", font=("Segoe UI", 9))
        style.configure("Card.TCheckbutton", background="#ffffff", foreground="#35415a", font=("Segoe UI", 9))
        style.configure(
            "Accent.TLabel", background="#eef2ff", foreground="#315efb",
            padding=(8, 3), font=("Segoe UI Semibold", 10),
        )
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 21), foreground="#15213a")
        style.configure(
            "Title.Accent.TLabel", background="#f4f6fb", foreground="#315efb",
            font=("Segoe UI Semibold", 21), padding=0,
        )
        style.configure("Sub.TLabel", foreground="#63708a", font=("Segoe UI", 9))
        style.configure("TLabelframe", background="#ffffff", bordercolor="#dfe5ef", relief="solid")
        style.configure("TLabelframe.Label", background="#ffffff", foreground="#35415a", font=("Segoe UI Semibold", 10))
        style.configure(
            "TCombobox", padding=6, fieldbackground="#ffffff", background="#ffffff",
            foreground="#172033", bordercolor="#dfe5ef", focuscolor="#dfe5ef",
            lightcolor="#dfe5ef", darkcolor="#dfe5ef", arrowcolor="#63708a",
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", "#ffffff"), ("focus", "#ffffff"), ("!focus", "#ffffff")],
            selectbackground=[("readonly", "#ffffff")],
            selectforeground=[("readonly", "#172033")],
            bordercolor=[("focus", "#dfe5ef"), ("!focus", "#dfe5ef")],
            lightcolor=[("focus", "#dfe5ef"), ("!focus", "#dfe5ef")],
            darkcolor=[("focus", "#dfe5ef"), ("!focus", "#dfe5ef")],
        )
        style.configure(
            "TEntry", padding=7, fieldbackground="#ffffff", foreground="#172033",
            bordercolor="#dfe5ef", focuscolor="#dfe5ef", lightcolor="#dfe5ef", darkcolor="#dfe5ef",
        )
        style.map(
            "TEntry",
            fieldbackground=[("disabled", "#f1f3f7"), ("focus", "#ffffff"), ("!focus", "#ffffff")],
            bordercolor=[("focus", "#dfe5ef"), ("!focus", "#dfe5ef")],
            lightcolor=[("focus", "#dfe5ef"), ("!focus", "#dfe5ef")],
            darkcolor=[("focus", "#dfe5ef"), ("!focus", "#dfe5ef")],
        )
        style.configure(
            "TButton", padding=(10, 7), font=("Segoe UI Semibold", 9),
            focuscolor="#dfe5ef", bordercolor="#dfe5ef",
        )
        style.configure(
            "Primary.TButton", padding=(8, 7), font=("Segoe UI Semibold", 9),
            background="#315efb", foreground="#ffffff", bordercolor="#315efb",
            focuscolor="#315efb",
        )
        style.map(
            "Primary.TButton",
            background=[("active", "#244bd0"), ("disabled", "#9baee8")],
            foreground=[("disabled", "#ffffff")],
            bordercolor=[("active", "#244bd0"), ("disabled", "#9baee8")],
        )
        style.configure("Status.TLabel", background="#eaf0ff", foreground="#294dc0", padding=(10, 7), font=("Segoe UI Semibold", 9))

        outer = ttk.Frame(self.root, padding=(22, 16, 22, 18))
        self.main_container = outer
        outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 12))
        heading = ttk.Frame(header)
        heading.pack(side="left", fill="x", expand=True)
        title_row = ttk.Frame(heading)
        title_row.pack(anchor="w")
        self.title_label = ttk.Label(title_row, text="Auto", style="Title.TLabel")
        self.title_label.pack(side="left")
        self.title_accent_label = ttk.Label(title_row, text="Clicker", style="Title.Accent.TLabel")
        self.title_accent_label.pack(side="left", padx=(5, 0))
        self.subtitle_label = ttk.Label(heading, text="", style="Sub.TLabel")
        self.subtitle_label.pack(anchor="w", pady=(1, 0))
        header_tools = ttk.Frame(header)
        header_tools.pack(side="right", anchor="e")
        language_row = ttk.Frame(header_tools)
        language_row.pack(anchor="e")
        self.language_label = ttk.Label(language_row, text="Language")
        self.language_label.pack(side="left", padx=(0, 5))
        self.language_box = ttk.Combobox(
            language_row, textvariable=self.language_display, values=tuple(LANGUAGE_NAMES.values()),
            state="readonly", width=12,
        )
        self.language_box.pack(side="left")
        self.language_box.bind("<<ComboboxSelected>>", self._language_selected)

        self.repeat_group = ttk.LabelFrame(outer, text="", padding=12)
        self.repeat_group.pack(fill="x", pady=(0, 10))
        self.target_label = ttk.Label(self.repeat_group, text="", style="Card.TLabel")
        self.target_label.grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.target_box = ttk.Combobox(self.repeat_group, textvariable=self.target_display, values=("Mouse", "Keyboard"), state="readonly", width=15)
        self.target_box.grid(row=1, column=0, sticky="ew", padx=(0, 12))
        self.target_box.bind("<<ComboboxSelected>>", self._target_selected)
        self.button_label = ttk.Label(self.repeat_group, text="", style="Card.TLabel")
        self.button_label.grid(row=0, column=1, sticky="w", pady=(0, 5))
        self.button_box = ttk.Combobox(self.repeat_group, textvariable=self.button_display, values=("Left", "Right", "Middle"), state="readonly", width=15)
        self.button_box.grid(row=1, column=1, sticky="ew")
        self.button_box.bind("<<ComboboxSelected>>", self._mouse_button_selected)
        self.key_label = ttk.Label(self.repeat_group, text="", style="Card.TLabel")
        self.key_label.grid(row=0, column=1, sticky="w", pady=(0, 5))
        self.key_value = ttk.Label(self.repeat_group, text="Space", style="Accent.TLabel")
        self.key_value.grid(row=1, column=1, sticky="w")
        self.key_capture = ttk.Button(self.repeat_group, text="", command=lambda: self._begin_capture("target"))
        self.key_capture.grid(row=1, column=1, sticky="e")
        self.repeat_group.columnconfigure(0, weight=1)
        self.repeat_group.columnconfigure(1, weight=1)

        self.position_row = ttk.Frame(self.repeat_group, style="Card.TFrame")
        self.position_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.position_label = ttk.Label(self.position_row, text="", style="Card.TLabel")
        self.position_label.pack(side="left")
        position_switch_box = ttk.Frame(self.position_row, style="Card.TFrame")
        position_switch_box.pack(side="right")
        self.position_switch_label = ttk.Label(position_switch_box, text="", style="Card.Sub.TLabel")
        self.position_switch_label.pack(side="left", padx=(0, 7))
        self.position_switch = tk.Canvas(
            position_switch_box, width=44, height=24, bg="#ffffff", bd=0,
            highlightthickness=0, takefocus=0, cursor="hand2",
        )
        self.position_switch.pack(side="left")
        self.position_switch.bind("<Button-1>", self._toggle_position)
        self.position_picker_row = ttk.Frame(self.repeat_group, style="Card.TFrame")
        self.position_picker_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.pick_position_button = ttk.Button(
            self.position_picker_row, text="", command=self._begin_position_pick,
        )
        self.pick_position_button.pack(side="right")
        self.position_coordinates_display = tk.StringVar(value="")
        self.position_coordinates_label = ttk.Label(
            self.position_picker_row, textvariable=self.position_coordinates_display,
            style="Accent.TLabel",
        )
        self.position_coordinates_label.pack(side="left", padx=(0, 8))
        self._draw_position_switch()

        self.sequence_row = ttk.Frame(self.repeat_group, style="Card.TFrame")
        self.sequence_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.sequence_label = ttk.Label(self.sequence_row, text="", style="Card.TLabel")
        self.sequence_label.pack(side="left")
        sequence_switch_box = ttk.Frame(self.sequence_row, style="Card.TFrame")
        sequence_switch_box.pack(side="right")
        self.sequence_switch_label = ttk.Label(sequence_switch_box, text="", style="Card.Sub.TLabel")
        self.sequence_switch_label.pack(side="left", padx=(0, 7))
        self.sequence_switch = tk.Canvas(
            sequence_switch_box, width=44, height=24, bg="#ffffff", bd=0,
            highlightthickness=0, takefocus=0, cursor="hand2",
        )
        self.sequence_switch.pack(side="left")
        self.sequence_switch.bind("<Button-1>", self._toggle_sequence)
        self.sequence_editor_row = ttk.Frame(self.repeat_group, style="Card.TFrame")
        self.sequence_editor_row.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.sequence_edit_button = ttk.Button(
            self.sequence_editor_row, text="", command=self._open_sequence_editor,
        )
        self.sequence_edit_button.pack(side="left")
        self.sequence_count_label = ttk.Label(self.sequence_editor_row, text="0", style="Accent.TLabel")
        self.sequence_count_label.pack(side="right")
        self._draw_sequence_switch()

        self.action_group = ttk.LabelFrame(outer, text="", padding=12)
        self.action_group.pack(fill="x", pady=(0, 10))
        self.action_label = ttk.Label(self.action_group, text="", style="Card.TLabel")
        self.action_label.grid(row=0, column=0, sticky="w", pady=(0, 5))
        self.action_box = ttk.Combobox(self.action_group, textvariable=self.action_display, values=("Repeat presses", "Hold down"), state="readonly")
        self.action_box.grid(row=1, column=0, sticky="ew", padx=(0, 12))
        self.action_box.bind("<<ComboboxSelected>>", self._action_selected)
        interval_heading = ttk.Frame(self.action_group, style="Card.TFrame")
        interval_heading.grid(row=0, column=1, sticky="ew", pady=(0, 5))
        self.interval_label = ttk.Label(interval_heading, text="", style="Card.TLabel")
        self.interval_label.pack(side="left")
        self.interval_heading = interval_heading
        self.variable_interval_check = ttk.Checkbutton(
            interval_heading, text="", variable=self.variable_interval,
            command=self._toggle_variable_interval, style="Card.TCheckbutton",
        )
        self.variable_interval_check.pack(side="right")
        self.interval_entry = ttk.Entry(self.action_group, textvariable=self.interval)
        self.interval_entry.grid(row=1, column=1, sticky="ew")
        numeric_validation = (self.root.register(self._valid_numeric_text), "%P")
        self.interval_entry.configure(validate="key", validatecommand=numeric_validation)
        self.interval_entry.bind("<Return>", self._finish_entry)
        self.interval_entry.bind("<KP_Enter>", self._finish_entry)
        self.interval_entry.bind("<FocusOut>", self._clear_entry_selection)
        self.interval_range_frame = ttk.Frame(self.action_group, style="Card.TFrame")
        self.interval_min_label = ttk.Label(self.interval_range_frame, text="", style="Card.Sub.TLabel")
        self.interval_min_label.pack(side="left", padx=(0, 3))
        self.interval_min_entry = ttk.Entry(self.interval_range_frame, textvariable=self.interval_min, width=5)
        self.interval_min_entry.pack(side="left")
        self.interval_range_dash = ttk.Label(self.interval_range_frame, text="–", style="Card.Sub.TLabel")
        self.interval_range_dash.pack(side="left", padx=3)
        self.interval_max_label = ttk.Label(self.interval_range_frame, text="", style="Card.Sub.TLabel")
        self.interval_max_label.pack(side="left", padx=(0, 3))
        self.interval_max_entry = ttk.Entry(self.interval_range_frame, textvariable=self.interval_max, width=5)
        self.interval_max_entry.pack(side="left")
        for entry in (self.interval_min_entry, self.interval_max_entry):
            entry.configure(validate="key", validatecommand=numeric_validation)
            entry.bind("<Return>", self._finish_entry)
            entry.bind("<KP_Enter>", self._finish_entry)
            entry.bind("<FocusOut>", self._clear_entry_selection)
        self.start_delay_label = ttk.Label(self.action_group, text="", style="Card.TLabel")
        self.start_delay_label.grid(row=2, column=0, sticky="w", pady=(10, 5))
        self.start_delay_entry = ttk.Entry(self.action_group, textvariable=self.start_delay)
        self.start_delay_entry.grid(row=2, column=1, sticky="ew", pady=(10, 0))
        self.start_delay_entry.configure(validate="key", validatecommand=numeric_validation)
        self.start_delay_entry.bind("<Return>", self._finish_entry)
        self.start_delay_entry.bind("<KP_Enter>", self._finish_entry)
        self.start_delay_entry.bind("<FocusOut>", self._clear_entry_selection)
        self.limit_row = ttk.Frame(self.action_group, style="Card.TFrame")
        self.limit_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.limit_check = ttk.Checkbutton(
            self.limit_row, text="", variable=self.limit_enabled,
            command=self._toggle_limit, style="Card.TCheckbutton",
        )
        self.limit_check.pack(side="left")
        self.limit_mode_box = ttk.Combobox(
            self.limit_row, textvariable=self.limit_mode_display, state="readonly", width=17,
        )
        self.limit_mode_box.pack(side="left", padx=(8, 6))
        self.limit_mode_box.bind("<<ComboboxSelected>>", self._limit_mode_selected)
        self.limit_entry = ttk.Entry(self.limit_row, textvariable=self.limit_value, width=9)
        self.limit_entry.pack(side="left", fill="x", expand=True)
        self.limit_entry.configure(validate="key", validatecommand=numeric_validation)
        self.limit_entry.bind("<Return>", self._finish_entry)
        self.limit_entry.bind("<KP_Enter>", self._finish_entry)
        self.limit_entry.bind("<FocusOut>", self._clear_entry_selection)
        self.action_group.columnconfigure(0, weight=1)
        self.action_group.columnconfigure(1, weight=1)

        self.hotkey_group = ttk.LabelFrame(outer, text="", padding=12)
        self.hotkey_group.pack(fill="x", pady=(0, 13))
        self.hotkey_label = ttk.Label(self.hotkey_group, text="", style="Card.TLabel")
        self.hotkey_label.pack(side="left")
        self.hotkey_value = ttk.Label(self.hotkey_group, text="F6", style="Accent.TLabel")
        self.hotkey_value.pack(side="left", padx=(12, 0))
        self.hotkey_capture = ttk.Button(
            self.hotkey_group, text="", style="Primary.TButton",
            command=lambda: self._begin_capture("hotkey"),
        )
        self.hotkey_capture.pack(side="right")

        footer = ttk.Frame(outer)
        footer.pack(fill="x")
        footer_row = ttk.Frame(footer)
        footer_row.pack(fill="x")
        self.status_label = ttk.Label(footer_row, textvariable=self.status, style="Status.TLabel", anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True, pady=(0, 10))
        self.compact_switch_box = ttk.Frame(footer_row)
        self.compact_switch_box.pack(side="right", padx=(8, 0), pady=(0, 10))
        self.compact_mode_label = ttk.Label(self.compact_switch_box, text="", style="Sub.TLabel")
        self.compact_mode_label.pack(side="left", padx=(0, 6))
        self.compact_mode_switch = tk.Canvas(
            self.compact_switch_box, width=44, height=24, bg="#f4f6fb", bd=0,
            highlightthickness=0, takefocus=0, cursor="hand2",
        )
        self.compact_mode_switch.pack(side="left")
        self.compact_mode_switch.bind("<Button-1>", self._toggle_compact_view)

        self._build_compact_ui()
        self.root.bind_all("<Button-1>", self._clear_focus_on_non_editable_click, add="+")

    def _build_compact_ui(self):
        self.compact_container = ttk.Frame(self.root, padding=6)
        self.compact_repeat_group = ttk.Frame(self.compact_container, style="Card.TFrame", padding=(7, 4))
        self.compact_repeat_group.pack(fill="x", pady=(0, 4))
        self.compact_target_label = ttk.Label(self.compact_repeat_group, text="", style="Card.TLabel")
        self.compact_target_label.grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.compact_button_label = ttk.Label(self.compact_repeat_group, text="", style="Card.TLabel")
        self.compact_button_label.grid(row=0, column=1, sticky="w", pady=(0, 2))
        self.compact_target_box = ttk.Combobox(
            self.compact_repeat_group, textvariable=self.target_display,
            values=("Mouse", "Keyboard"), state="readonly", width=12,
        )
        self.compact_target_box.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.compact_target_box.bind("<<ComboboxSelected>>", self._target_selected)
        self.compact_button_box = ttk.Combobox(
            self.compact_repeat_group, textvariable=self.button_display,
            values=("Left", "Right", "Middle"), state="readonly", width=12,
        )
        self.compact_button_box.grid(row=1, column=1, sticky="ew")
        self.compact_button_box.bind("<<ComboboxSelected>>", self._mouse_button_selected)
        self.compact_key_value = ttk.Label(self.compact_repeat_group, text="Space", style="Accent.TLabel")
        self.compact_key_value.grid(row=1, column=1, sticky="w")
        self.compact_key_capture = ttk.Button(
            self.compact_repeat_group, text="", command=lambda: self._begin_capture("target"),
        )
        self.compact_key_capture.grid(row=1, column=1, sticky="e")
        self.compact_repeat_group.columnconfigure(0, weight=1)
        self.compact_repeat_group.columnconfigure(1, weight=1)

        self.compact_action_group = ttk.Frame(self.compact_container, style="Card.TFrame", padding=(7, 4))
        self.compact_action_group.pack(fill="x", pady=(0, 4))
        self.compact_action_label = ttk.Label(self.compact_action_group, text="", style="Card.TLabel")
        self.compact_action_label.grid(row=0, column=0, sticky="w", pady=(0, 2))
        interval_heading = ttk.Frame(self.compact_action_group, style="Card.TFrame")
        interval_heading.grid(row=0, column=1, sticky="ew", pady=(0, 2))
        self.compact_interval_label = ttk.Label(interval_heading, text="", style="Card.TLabel")
        self.compact_interval_label.pack(side="left")
        self.compact_variable_check = ttk.Checkbutton(
            interval_heading, text="", variable=self.variable_interval,
            command=self._toggle_variable_interval, style="Card.TCheckbutton",
        )
        self.compact_variable_check.pack(side="right")
        self.compact_action_box = ttk.Combobox(
            self.compact_action_group, textvariable=self.action_display,
            values=("Repeat presses", "Hold down"), state="readonly", width=12,
        )
        self.compact_action_box.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.compact_action_box.bind("<<ComboboxSelected>>", self._action_selected)
        self.compact_interval_entry = ttk.Entry(self.compact_action_group, textvariable=self.interval)
        self.compact_interval_entry.grid(row=1, column=1, sticky="ew")
        numeric_validation = (self.root.register(self._valid_numeric_text), "%P")
        self.compact_interval_entry.configure(validate="key", validatecommand=numeric_validation)
        self.compact_interval_entry.bind("<Return>", self._finish_entry)
        self.compact_interval_entry.bind("<KP_Enter>", self._finish_entry)
        self.compact_interval_entry.bind("<FocusOut>", self._clear_entry_selection)
        self.compact_interval_range_frame = ttk.Frame(self.compact_action_group, style="Card.TFrame")
        self.compact_interval_min_entry = ttk.Entry(
            self.compact_interval_range_frame, textvariable=self.interval_min, width=5,
        )
        self.compact_interval_min_entry.pack(side="left")
        ttk.Label(self.compact_interval_range_frame, text="–", style="Card.Sub.TLabel").pack(side="left", padx=4)
        self.compact_interval_max_entry = ttk.Entry(
            self.compact_interval_range_frame, textvariable=self.interval_max, width=5,
        )
        self.compact_interval_max_entry.pack(side="left")
        for entry in (self.compact_interval_min_entry, self.compact_interval_max_entry):
            entry.configure(validate="key", validatecommand=numeric_validation)
            entry.bind("<Return>", self._finish_entry)
            entry.bind("<KP_Enter>", self._finish_entry)
            entry.bind("<FocusOut>", self._clear_entry_selection)
        self.compact_action_group.columnconfigure(0, weight=1)
        self.compact_action_group.columnconfigure(1, weight=1)

        self.compact_hotkey_group = ttk.Frame(self.compact_container, style="Card.TFrame", padding=(7, 4))
        self.compact_hotkey_group.pack(fill="x", pady=(0, 4))
        self.compact_mode_box_mini = ttk.Frame(self.compact_hotkey_group, style="Card.TFrame")
        self.compact_mode_box_mini.pack(side="left", padx=(0, 14))
        self.compact_mode_label_mini = ttk.Label(
            self.compact_mode_box_mini, text="", style="Card.Sub.TLabel",
        )
        self.compact_mode_label_mini.pack(side="left", padx=(0, 4))
        self.compact_mode_switch_mini = tk.Canvas(
            self.compact_mode_box_mini, width=44, height=24, bg="#ffffff", bd=0,
            highlightthickness=0, takefocus=0, cursor="hand2",
        )
        self.compact_mode_switch_mini.pack(side="left")
        self.compact_mode_switch_mini.bind("<Button-1>", self._toggle_compact_view)
        self.compact_hotkey_separator = ttk.Separator(self.compact_hotkey_group, orient="vertical")
        self.compact_hotkey_separator.pack(side="left", fill="y", padx=(0, 10), pady=2)
        self.compact_hotkey_value = ttk.Label(self.compact_hotkey_group, text="F6", style="Accent.TLabel")
        self.compact_hotkey_value.pack(side="left", padx=(0, 8))
        self.compact_hotkey_capture = ttk.Button(
            self.compact_hotkey_group, text="", style="Primary.TButton",
            command=lambda: self._begin_capture("hotkey"),
        )
        self.compact_hotkey_capture.pack(side="right")
        self._draw_compact_switch()

    def _refresh_language(self):
        lang = self.language.get()
        if lang not in TEXT:
            self.language.set("en")
            lang = "en"
        t = TEXT[lang]
        self.language_box.configure(values=tuple(LANGUAGE_NAMES.values()))
        self.language_display.set(LANGUAGE_NAMES[lang])
        self.root.title(t["title"])
        self.subtitle_label.configure(text=t["subtitle"])
        self.language_label.configure(text=t["language"])
        self.repeat_group.configure(text=t["repeat"])
        self.target_label.configure(text=t["target"])
        self.target_box.configure(values=(t["mouse"], t["keyboard"]))
        self.button_label.configure(text=t["button"])
        self.button_box.configure(values=(t["left"], t["right"], t["middle"]))
        self.key_label.configure(text=t["key"])
        self.key_capture.configure(text=t["capture"])
        self.position_label.configure(text=t["choose_position"])
        self.pick_position_button.configure(text=t["pick_position"])
        self.sequence_label.configure(text=t["sequence"])
        self.sequence_edit_button.configure(text=t["edit_sequence"])
        self.action_group.configure(text=t["action"])
        self.action_label.configure(text=t["action"])
        self.action_box.configure(values=(t["tap"], t["hold"]))
        self.interval_label.configure(text=t["interval"])
        self.variable_interval_check.configure(text=t["variable"])
        self.interval_min_label.configure(text=t["min"])
        self.interval_max_label.configure(text=t["max"])
        self.start_delay_label.configure(text=t["start_delay"])
        self.limit_check.configure(text=t["limit_run"])
        self.compact_mode_label.configure(text=t["compact_mode"])
        self.compact_mode_label_mini.configure(text=t["mini_mode"])
        self.compact_target_label.configure(text=t["target"])
        self.compact_button_label.configure(text=t["button"])
        self.compact_target_box.configure(values=(t["mouse"], t["keyboard"]))
        self.compact_button_box.configure(values=(t["left"], t["right"], t["middle"]))
        self.compact_key_value.configure(text=key_label(self.target_vk))
        self.compact_key_capture.configure(text=t["capture"])
        self.compact_action_label.configure(text=t["action"])
        self.compact_action_box.configure(values=(t["tap"], t["hold"]))
        self.compact_interval_label.configure(text=t["interval"])
        self.compact_variable_check.configure(text=t["variable"])
        self.compact_hotkey_value.configure(text=key_label(self.hotkey_vk))
        self.compact_hotkey_capture.configure(text=t["set_hotkey"])
        self.hotkey_group.configure(text=t["hotkey"])
        self.hotkey_label.configure(text=t["hotkey"])
        self.hotkey_capture.configure(text=t["set_hotkey"])
        self._refresh_target()
        self._refresh_action()
        self._refresh_limit_controls()
        if self.sequence_editor is not None:
            self._refresh_sequence_editor_language()
        self._refresh_status()

    def _language_selected(self, _event=None):
        selected = self.language_display.get()
        self.language.set(next((code for code, name in LANGUAGE_NAMES.items() if name == selected), "en"))
        self._refresh_language()
        self._clear_focus()

    def _refresh_target(self):
        lang = self.language.get()
        target = self.target.get()
        self.target_display.set(TEXT[lang][target])
        self.button_display.set(TEXT[lang][self.mouse_button.get()])
        self.key_value.configure(text=key_label(self.target_vk))
        self.compact_key_value.configure(text=key_label(self.target_vk))
        self._refresh_compact_target_controls()
        self._refresh_repeat_mode()

    def _refresh_compact_target_controls(self):
        if self.target.get() == "mouse":
            self.compact_button_label.grid()
            self.compact_button_box.grid()
            self.compact_key_value.grid_remove()
            self.compact_key_capture.grid_remove()
        else:
            self.compact_button_label.grid_remove()
            self.compact_button_box.grid_remove()
            self.compact_key_value.grid(row=1, column=1, sticky="w")
            self.compact_key_capture.grid(row=1, column=1, sticky="e")

    def _draw_position_switch(self):
        self.position_switch.delete("all")
        track = "#315efb" if self.position_enabled else "#cbd2df"
        self.position_switch.create_oval(1, 1, 23, 23, fill=track, outline=track)
        self.position_switch.create_oval(21, 1, 43, 23, fill=track, outline=track)
        self.position_switch.create_rectangle(12, 1, 32, 23, fill=track, outline=track)
        thumb_left = 23 if self.position_enabled else 3
        self.position_switch.create_oval(thumb_left - 1, 3, thumb_left + 17, 21, fill="#ffffff", outline="#ffffff")

    def _draw_compact_switch(self):
        track = "#315efb" if self.compact_view.get() else "#cbd2df"
        for switch in (self.compact_mode_switch, self.compact_mode_switch_mini):
            switch.delete("all")
            switch.create_oval(1, 1, 23, 23, fill=track, outline=track)
            switch.create_oval(21, 1, 43, 23, fill=track, outline=track)
            switch.create_rectangle(12, 1, 32, 23, fill=track, outline=track)
            thumb_left = 23 if self.compact_view.get() else 3
            switch.create_oval(thumb_left - 1, 3, thumb_left + 17, 21, fill="#ffffff", outline="#ffffff")

    def _refresh_position_controls(self):
        self.position_switch_label.configure(text=self.t("position_on" if self.position_enabled else "position_off"))
        self._draw_position_switch()
        if self.position_coordinates is None:
            self.position_coordinates_display.set(self.t("position_none"))
        else:
            self.position_coordinates_display.set(self.t("position_coords").format(*self.position_coordinates))
        position_available = self.target.get() == "mouse" and not self.sequence_enabled
        if position_available:
            self.position_row.grid()
        else:
            self.position_row.grid_remove()
        if position_available and self.position_enabled:
            self.position_picker_row.grid()
        else:
            self.position_picker_row.grid_remove()

    def _draw_sequence_switch(self):
        self.sequence_switch.delete("all")
        track = "#315efb" if self.sequence_enabled else "#cbd2df"
        self.sequence_switch.create_oval(1, 1, 23, 23, fill=track, outline=track)
        self.sequence_switch.create_oval(21, 1, 43, 23, fill=track, outline=track)
        self.sequence_switch.create_rectangle(12, 1, 32, 23, fill=track, outline=track)
        thumb_left = 23 if self.sequence_enabled else 3
        self.sequence_switch.create_oval(thumb_left - 1, 3, thumb_left + 17, 21, fill="#ffffff", outline="#ffffff")

    def _refresh_sequence_controls(self):
        self.sequence_switch_label.configure(text=self.t("position_on" if self.sequence_enabled else "position_off"))
        self._draw_sequence_switch()
        self.sequence_count_label.configure(text=str(len(self.sequence_steps)))
        if self.sequence_enabled:
            self.sequence_editor_row.grid()
        else:
            self.sequence_editor_row.grid_remove()

    def _refresh_repeat_mode(self):
        if self.sequence_enabled:
            for widget in (self.target_label, self.target_box, self.button_label, self.button_box,
                           self.key_label, self.key_value, self.key_capture):
                widget.grid_remove()
            self.action_group.configure(text=self.t("sequence_timing"))
            for widget in (self.action_label, self.action_box, self.interval_heading,
                           self.interval_entry, self.interval_range_frame):
                widget.grid_remove()
            self.start_delay_label.grid(row=0, column=0, sticky="w", pady=(0, 5))
            self.start_delay_entry.grid(row=0, column=1, sticky="ew")
            self.limit_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 4))
        else:
            self.action_group.configure(text=self.t("action"))
            if self.target.get() == "mouse":
                self.target_label.grid(row=0, column=0, sticky="w", pady=(0, 5))
                self.target_box.grid(row=1, column=0, sticky="ew", padx=(0, 12))
                self.button_label.grid(row=0, column=1, sticky="w", pady=(0, 5))
                self.button_box.grid(row=1, column=1, sticky="ew")
                self.key_label.grid_remove()
                self.key_value.grid_remove()
                self.key_capture.grid_remove()
            else:
                self.target_label.grid(row=0, column=0, sticky="w", pady=(0, 5))
                self.target_box.grid(row=1, column=0, sticky="ew", padx=(0, 12))
                self.button_label.grid_remove()
                self.button_box.grid_remove()
                self.key_label.grid(row=0, column=1, sticky="w", pady=(0, 5))
                self.key_value.grid(row=1, column=1, sticky="w")
                self.key_capture.grid(row=1, column=1, sticky="e")
            self.action_label.grid(row=0, column=0, sticky="w", pady=(0, 5))
            self.action_box.grid(row=1, column=0, sticky="ew", padx=(0, 12))
            self.interval_heading.grid(row=0, column=1, sticky="ew", pady=(0, 5))
            self._refresh_interval_widgets()
            self.start_delay_label.grid(row=2, column=0, sticky="w", pady=(10, 5))
            self.start_delay_entry.grid(row=2, column=1, sticky="ew", pady=(10, 0))
            self.limit_row.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(4, 4))

        self._refresh_position_controls()
        self._refresh_sequence_controls()
        self._refresh_limit_controls()
        if not self.compact_view.get():
            self.root.update_idletasks()
            height = self.root.winfo_reqheight()
            self.root.geometry(f"430x{height}")

    def _refresh_interval_widgets(self):
        if self.variable_interval.get():
            self.interval_entry.grid_remove()
            self.interval_range_frame.grid(row=1, column=1, sticky="ew")
        else:
            self.interval_range_frame.grid_remove()
            self.interval_entry.grid(row=1, column=1, sticky="ew")
        self._refresh_compact_interval_widgets()

    def _refresh_compact_interval_widgets(self):
        if self.variable_interval.get():
            self.compact_interval_entry.grid_remove()
            self.compact_interval_range_frame.grid(row=1, column=1, sticky="w")
        else:
            self.compact_interval_range_frame.grid_remove()
            self.compact_interval_entry.grid(row=1, column=1, sticky="ew")

    def _toggle_compact_view(self, _event=None):
        self.compact_view.set(not self.compact_view.get())
        self._draw_compact_switch()
        if self.compact_view.get():
            self.stop()
            self.compact_saved_modes = {
                "sequence_enabled": self.sequence_enabled,
                "position_enabled": self.position_enabled,
            }
            self.sequence_enabled = False
            self.position_enabled = False
            self.main_container.pack_forget()
            self.compact_container.pack(fill="both", expand=True)
            self._refresh_repeat_mode()
            self._refresh_status()
            self.root.update_idletasks()
            self.root.geometry(f"340x{self.root.winfo_reqheight()}")
        else:
            self.stop()
            self.compact_container.pack_forget()
            self.main_container.pack(fill="both", expand=True)
            if self.compact_saved_modes is not None:
                self.sequence_enabled = self.compact_saved_modes["sequence_enabled"]
                self.position_enabled = self.compact_saved_modes["position_enabled"]
                self.compact_saved_modes = None
            self._refresh_repeat_mode()
            self._refresh_status()
        self._clear_focus()

    def _refresh_limit_controls(self):
        t = self.t
        count_label = t("limit_cycles" if self.sequence_enabled else "limit_presses")
        if self.action.get() == "hold" and not self.sequence_enabled:
            if self.limit_mode.get() != "duration":
                self.limit_value.set("10000")
            self.limit_mode.set("duration")
            self.limit_mode_box.configure(values=(t("limit_duration"),))
        else:
            self.limit_mode_box.configure(values=(count_label, t("limit_duration")))
        self.limit_mode_display.set(t("limit_duration") if self.limit_mode.get() == "duration" else count_label)
        state = "readonly" if self.limit_enabled.get() and not (self.action.get() == "hold" and not self.sequence_enabled) else "disabled"
        self.limit_mode_box.configure(state=state)
        self.limit_entry.configure(state="normal" if self.limit_enabled.get() else "disabled")
        if self.limit_enabled.get():
            if not self.limit_mode_box.winfo_manager():
                self.limit_mode_box.pack(side="left", padx=(8, 6))
            if not self.limit_entry.winfo_manager():
                self.limit_entry.pack(side="left", fill="x", expand=True)
        else:
            self.limit_mode_box.pack_forget()
            self.limit_entry.pack_forget()

    def _toggle_limit(self):
        if self.limit_enabled.get() and not self.limit_value.get().strip():
            self.limit_value.set("10000" if self.limit_mode.get() == "duration" else "10")
        self._refresh_limit_controls()
        self._clear_focus()

    def _limit_mode_selected(self, _event=None):
        self.limit_mode.set(
            "duration" if self.limit_mode_display.get() == self.t("limit_duration") else "count"
        )
        self.limit_value.set("10000" if self.limit_mode.get() == "duration" else "10")
        self._refresh_limit_controls()
        self._clear_focus()

    def _toggle_variable_interval(self):
        if self.variable_interval.get():
            if not self.interval_range_initialized:
                try:
                    current = int(self.interval.get().strip())
                    if not 1 <= current <= 3_600_000:
                        current = 100
                except ValueError:
                    current = 100
                self.interval_min.set(str(current))
                self.interval_max.set(str(current))
                self.interval_range_initialized = True
        else:
            self.interval.set(self.interval_min.get())
        self._refresh_interval_widgets()
        self._refresh_action()
        self._clear_focus()

    def _interval_values_changed(self, *_args):
        worker = self.run_worker
        if worker is None or not worker.is_alive() or self.sequence_enabled:
            return
        try:
            if self.variable_interval.get():
                minimum = int(self.interval_min.get().strip())
                maximum = int(self.interval_max.get().strip())
                if not 1 <= minimum <= maximum <= 3_600_000:
                    return
                worker.update_interval(True, minimum, minimum, maximum)
            else:
                interval = int(self.interval.get().strip())
                if not 1 <= interval <= 3_600_000:
                    return
                worker.update_interval(False, interval, interval, interval)
        except ValueError:
            # Keep the last valid timing while a field is being edited.
            return

    def _toggle_sequence(self, _event=None):
        self.stop()
        if not self.sequence_enabled and not self.sequence_steps:
            if self.target.get() == "mouse":
                self.sequence_steps.append({
                    "kind": "mouse", "button": self.mouse_button.get(), "vk": self.target_vk,
                    "hold_ms": 0, "pause_ms": 100,
                    "variable_pause": False, "pause_min_ms": 100, "pause_max_ms": 100,
                })
            else:
                self.sequence_steps.append({
                    "kind": "keyboard", "button": self.mouse_button.get(), "vk": self.target_vk,
                    "hold_ms": 0, "pause_ms": 100,
                    "variable_pause": False, "pause_min_ms": 100, "pause_max_ms": 100,
                })
        self.sequence_enabled = not self.sequence_enabled
        self._refresh_repeat_mode()
        self._refresh_status()
        self._clear_focus()

    def _open_sequence_editor(self):
        if self.active:
            self.stop()
        if self.sequence_editor is not None:
            self.sequence_editor.deiconify()
            self.sequence_editor.lift()
            return

        dialog = tk.Toplevel(self.root)
        self.sequence_editor = dialog
        dialog.title(self.t("sequence_editor"))
        dialog.geometry("640x540")
        dialog.minsize(580, 480)
        dialog.transient(self.root)
        dialog.protocol("WM_DELETE_WINDOW", self._close_sequence_editor)

        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        self.sequence_hint_label = ttk.Label(body, text="", style="Sub.TLabel", wraplength=590)
        self.sequence_hint_label.pack(fill="x", pady=(0, 10))

        list_frame = ttk.Frame(body)
        list_frame.pack(fill="both", expand=True)
        self.sequence_tree = ttk.Treeview(
            list_frame, columns=("step", "input", "hold", "pause"), show="headings",
            selectmode="browse", height=7,
        )
        self.sequence_tree.column("step", width=55, minwidth=45, stretch=False, anchor="center")
        self.sequence_tree.column("input", width=280, minwidth=160, stretch=True)
        self.sequence_tree.column("hold", width=95, minwidth=75, stretch=False, anchor="center")
        self.sequence_tree.column("pause", width=125, minwidth=95, stretch=False, anchor="center")
        sequence_scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=self.sequence_tree.yview)
        self.sequence_tree.configure(yscrollcommand=sequence_scrollbar.set)
        self.sequence_tree.pack(side="left", fill="both", expand=True)
        sequence_scrollbar.pack(side="right", fill="y")
        self.sequence_tree.bind("<<TreeviewSelect>>", self._sequence_selection_changed)

        toolbar = ttk.Frame(body)
        toolbar.pack(fill="x", pady=(10, 10))
        self.sequence_add_mouse_button = ttk.Button(
            toolbar, text="", command=lambda: self._add_sequence_step("mouse"),
        )
        self.sequence_add_mouse_button.pack(side="left")
        self.sequence_add_key_button = ttk.Button(
            toolbar, text="", command=lambda: self._add_sequence_step("keyboard"),
        )
        self.sequence_add_key_button.pack(side="left", padx=(7, 0))
        self.sequence_remove_button = ttk.Button(toolbar, text="", command=self._remove_sequence_step)
        self.sequence_remove_button.pack(side="right")
        self.sequence_down_button = ttk.Button(toolbar, text="↓", width=3, command=lambda: self._move_sequence_step(1))
        self.sequence_down_button.pack(side="right", padx=(7, 0))
        self.sequence_up_button = ttk.Button(toolbar, text="↑", width=3, command=lambda: self._move_sequence_step(-1))
        self.sequence_up_button.pack(side="right", padx=(7, 0))

        details = ttk.LabelFrame(body, text="", padding=12)
        details.pack(fill="x")
        self.sequence_details = details
        self.sequence_mouse_frame = ttk.Frame(details)
        self.sequence_mouse_label = ttk.Label(self.sequence_mouse_frame, text="", style="Card.TLabel")
        self.sequence_mouse_label.pack(side="left")
        self.sequence_button_box = ttk.Combobox(
            self.sequence_mouse_frame, textvariable=self.sequence_button_display,
            values=("Left", "Right", "Middle"), state="readonly", width=12,
        )
        self.sequence_button_box.pack(side="left", padx=(8, 0))
        self.sequence_position_button = ttk.Button(
            self.sequence_mouse_frame, text="", command=self._begin_sequence_position_pick,
        )
        self.sequence_position_button.pack(side="left", padx=(8, 0))
        self.sequence_clear_position_button = ttk.Button(
            self.sequence_mouse_frame, text="", command=self._clear_sequence_position,
        )
        self.sequence_clear_position_button.pack(side="left", padx=(6, 0))
        self.sequence_position_label = ttk.Label(
            self.sequence_mouse_frame, textvariable=self.sequence_position_display,
            style="Accent.TLabel",
        )
        self.sequence_position_label.pack(side="left", padx=(8, 0))
        self.sequence_key_frame = ttk.Frame(details)
        self.sequence_key_label = ttk.Label(self.sequence_key_frame, text="", style="Card.TLabel")
        self.sequence_key_label.pack(side="left")
        self.sequence_key_value = ttk.Label(self.sequence_key_frame, text="Space", style="Accent.TLabel")
        self.sequence_key_value.pack(side="left", padx=(8, 0))
        self.sequence_capture_button = ttk.Button(
            self.sequence_key_frame, text="", command=lambda: self._begin_capture("sequence"),
        )
        self.sequence_capture_button.pack(side="left", padx=(8, 0))

        numeric_validation = (self.root.register(self._valid_numeric_text), "%P")
        self.sequence_hold_label = ttk.Label(details, text="", style="Card.TLabel")
        self.sequence_hold_label.grid(row=1, column=0, sticky="w", pady=(12, 5))
        self.sequence_hold_entry = ttk.Entry(details, textvariable=self.sequence_hold, width=10)
        self.sequence_hold_entry.grid(row=2, column=0, sticky="ew", padx=(0, 12))
        self.sequence_hold_entry.configure(validate="key", validatecommand=numeric_validation)
        self.sequence_hold_entry.bind("<FocusOut>", self._clear_entry_selection)
        pause_heading = ttk.Frame(details, style="Card.TFrame")
        pause_heading.grid(row=1, column=1, sticky="ew", pady=(12, 5))
        self.sequence_pause_label = ttk.Label(pause_heading, text="", style="Card.TLabel")
        self.sequence_pause_label.pack(side="left")
        self.sequence_pause_variable_check = ttk.Checkbutton(
            pause_heading, text="", variable=self.sequence_pause_variable,
            command=self._toggle_sequence_pause_variable, style="Card.TCheckbutton",
        )
        self.sequence_pause_variable_check.pack(side="right")
        self.sequence_pause_entry = ttk.Entry(details, textvariable=self.sequence_pause, width=10)
        self.sequence_pause_entry.grid(row=2, column=1, sticky="ew")
        self.sequence_pause_entry.configure(validate="key", validatecommand=numeric_validation)
        self.sequence_pause_entry.bind("<FocusOut>", self._clear_entry_selection)
        self.sequence_pause_range_frame = ttk.Frame(details, style="Card.TFrame")
        self.sequence_pause_min_label = ttk.Label(self.sequence_pause_range_frame, text="", style="Card.Sub.TLabel")
        self.sequence_pause_min_label.pack(side="left", padx=(0, 3))
        self.sequence_pause_min_entry = ttk.Entry(
            self.sequence_pause_range_frame, textvariable=self.sequence_pause, width=6,
        )
        self.sequence_pause_min_entry.pack(side="left")
        self.sequence_pause_range_dash = ttk.Label(self.sequence_pause_range_frame, text="–", style="Card.Sub.TLabel")
        self.sequence_pause_range_dash.pack(side="left", padx=4)
        self.sequence_pause_max_label = ttk.Label(self.sequence_pause_range_frame, text="", style="Card.Sub.TLabel")
        self.sequence_pause_max_label.pack(side="left", padx=(0, 3))
        self.sequence_pause_max_entry = ttk.Entry(
            self.sequence_pause_range_frame, textvariable=self.sequence_pause_max, width=6,
        )
        self.sequence_pause_max_entry.pack(side="left")
        self.sequence_pause_range_frame.grid(row=2, column=1, sticky="w")
        for entry in (self.sequence_pause_min_entry, self.sequence_pause_max_entry):
            entry.configure(validate="key", validatecommand=numeric_validation)
            entry.bind("<FocusOut>", self._clear_entry_selection)
        self.sequence_apply_button = ttk.Button(details, text="", command=self._apply_sequence_editor_values)
        self.sequence_apply_button.grid(row=3, column=1, sticky="e", pady=(10, 0))
        details.columnconfigure(0, weight=1)
        details.columnconfigure(1, weight=1)

        bottom = ttk.Frame(body)
        bottom.pack(fill="x", pady=(12, 0))
        self.sequence_import_button = ttk.Button(
            bottom, text="", command=self._import_sequence,
        )
        self.sequence_import_button.pack(side="left")
        self.sequence_export_button = ttk.Button(
            bottom, text="", command=self._export_sequence,
        )
        self.sequence_export_button.pack(side="left", padx=(7, 0))
        self.sequence_done_button = ttk.Button(bottom, text="", style="Primary.TButton", command=self._close_sequence_editor)
        self.sequence_done_button.pack(side="right")

        self._refresh_sequence_editor_language()
        initial_selection = 0 if self.sequence_steps else None
        self._render_sequence_rows(initial_selection)
        dialog.grab_set()
        dialog.focus_set()

    def _refresh_sequence_editor_language(self):
        if self.sequence_editor is None:
            return
        t = TEXT[self.language.get()]
        self.sequence_editor.title(t["sequence_editor"])
        self.sequence_hint_label.configure(text=t["sequence_hint"])
        self.sequence_tree.heading("step", text=t["step"])
        self.sequence_tree.heading("input", text=t["input"])
        self.sequence_tree.heading("hold", text=t["hold_ms"])
        self.sequence_tree.heading("pause", text=t["pause_ms"])
        self.sequence_add_mouse_button.configure(text=t["add_mouse_step"])
        self.sequence_add_key_button.configure(text=t["add_key_step"])
        self.sequence_remove_button.configure(text=t["remove_step"])
        self.sequence_mouse_label.configure(text=t["button"])
        self.sequence_key_label.configure(text=t["key"])
        self.sequence_button_box.configure(values=(t["left"], t["right"], t["middle"]))
        self.sequence_position_button.configure(text=t["pick_step_position"])
        self.sequence_clear_position_button.configure(text=t["clear_position"])
        self.sequence_hold_label.configure(text=t["hold_ms"])
        self.sequence_pause_label.configure(text=t["pause_ms"])
        self.sequence_pause_variable_check.configure(text=t["variable"])
        self.sequence_pause_min_label.configure(text=t["min"])
        self.sequence_pause_max_label.configure(text=t["max"])
        self.sequence_apply_button.configure(text=t["apply_step"])
        self.sequence_import_button.configure(text=t["import_sequence"])
        self.sequence_export_button.configure(text=t["export_sequence"])
        self.sequence_done_button.configure(text=t["done"])
        self._refresh_capture_buttons()
        self._render_sequence_rows(self.sequence_selected_index)

    @staticmethod
    def _sequence_file_integer(value, minimum, maximum):
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("Invalid integer value")
        return value

    @classmethod
    def _parse_sequence_file(cls, document):
        if not isinstance(document, dict):
            raise ValueError("Invalid document")
        if document.get("format") != "auto-clicker-sequence" or type(document.get("version")) is not int or document["version"] != 1:
            raise ValueError("Unsupported sequence format")
        steps = document.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError("The sequence has no steps")
        if len(steps) > MAX_SEQUENCE_STEPS:
            raise ValueError("The sequence has too many steps")

        imported = []
        for raw_step in steps:
            if not isinstance(raw_step, dict):
                raise ValueError("Invalid step")
            kind = raw_step.get("type")
            if kind not in ("mouse", "keyboard"):
                raise ValueError("Invalid step type")
            hold_ms = cls._sequence_file_integer(raw_step.get("hold_ms"), 0, 3_600_000)
            pause_ms = cls._sequence_file_integer(raw_step.get("pause_ms"), 0, 3_600_000)
            variable_pause = raw_step.get("variable_pause", False)
            if type(variable_pause) is not bool:
                raise ValueError("Invalid variable pause setting")
            if variable_pause:
                pause_min_ms = cls._sequence_file_integer(raw_step.get("pause_min_ms"), 0, 3_600_000)
                pause_max_ms = cls._sequence_file_integer(raw_step.get("pause_max_ms"), 0, 3_600_000)
                if pause_min_ms > pause_max_ms:
                    raise ValueError("Invalid variable pause range")
                pause_ms = pause_min_ms
            else:
                pause_min_ms = pause_max_ms = pause_ms

            step = {
                "kind": kind,
                "button": "left",
                "vk": 0x20,
                "hold_ms": hold_ms,
                "pause_ms": pause_ms,
                "variable_pause": variable_pause,
                "pause_min_ms": pause_min_ms,
                "pause_max_ms": pause_max_ms,
                "position": None,
            }
            if kind == "mouse":
                button = raw_step.get("button")
                if button not in ("left", "right", "middle"):
                    raise ValueError("Invalid mouse button")
                position = raw_step.get("position")
                if position is not None:
                    if not isinstance(position, list) or len(position) != 2:
                        raise ValueError("Invalid screen position")
                    step["position"] = tuple(
                        cls._sequence_file_integer(coordinate, -2_147_483_648, 2_147_483_647)
                        for coordinate in position
                    )
                step["button"] = button
            else:
                vk = cls._sequence_file_integer(raw_step.get("vk"), 1, 255)
                if vk in MODIFIER_KEYS or raw_step.get("position") is not None:
                    raise ValueError("Invalid keyboard input")
                step["vk"] = vk
            imported.append(step)
        return imported

    def _export_sequence(self):
        if self.capture_kind is not None:
            self._cancel_capture()
        if not self._apply_sequence_editor_values():
            return
        if not self.sequence_steps:
            messagebox.showerror(self.t("sequence_editor"), self.t("empty_sequence"), parent=self.sequence_editor)
            return
        path = filedialog.asksaveasfilename(
            parent=self.sequence_editor,
            title=self.t("export_sequence"),
            defaultextension=".json",
            initialfile="sequence.json",
            filetypes=((self.t("json_files"), "*.json"), (self.t("all_files"), "*.*")),
        )
        if not path:
            return
        document_steps = []
        for step in self.sequence_steps:
            data = {
                "type": step["kind"],
                "hold_ms": step["hold_ms"],
                "pause_ms": step["pause_ms"],
                "variable_pause": bool(step.get("variable_pause", False)),
                "pause_min_ms": step.get("pause_min_ms", step["pause_ms"]),
                "pause_max_ms": step.get("pause_max_ms", step["pause_ms"]),
            }
            if step["kind"] == "mouse":
                data["button"] = step["button"]
                position = step.get("position")
                data["position"] = list(position) if position is not None else None
            else:
                data["vk"] = step["vk"]
            document_steps.append(data)
        document = {"format": "auto-clicker-sequence", "version": 1, "steps": document_steps}
        try:
            if len(document_steps) > MAX_SEQUENCE_STEPS:
                raise ValueError("The sequence has too many steps")
            serialized = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            if len(serialized) > MAX_SEQUENCE_FILE_BYTES:
                raise ValueError("The sequence file exceeds the supported size limit")
            with open(path, "wb") as sequence_file:
                sequence_file.write(serialized)
        except (OSError, ValueError) as error:
            messagebox.showerror(
                self.t("sequence_editor"), self.t("sequence_file_error").format(error),
                parent=self.sequence_editor,
            )

    def _import_sequence(self):
        if self.capture_kind is not None:
            self._cancel_capture()
        path = filedialog.askopenfilename(
            parent=self.sequence_editor,
            title=self.t("import_sequence"),
            filetypes=((self.t("json_files"), "*.json"), (self.t("all_files"), "*.*")),
        )
        if not path:
            return
        try:
            with open(path, "rb") as sequence_file:
                raw_document = sequence_file.read(MAX_SEQUENCE_FILE_BYTES + 1)
            if len(raw_document) > MAX_SEQUENCE_FILE_BYTES:
                raise ValueError("The sequence file exceeds the supported size limit")
            document = json.loads(raw_document.decode("utf-8"))
            imported_steps = self._parse_sequence_file(document)
        except (json.JSONDecodeError, UnicodeError, ValueError, TypeError, KeyError, RecursionError):
            messagebox.showerror(
                self.t("sequence_editor"), self.t("invalid_sequence_file"),
                parent=self.sequence_editor,
            )
            return
        except OSError as error:
            messagebox.showerror(
                self.t("sequence_editor"), self.t("sequence_file_error").format(error),
                parent=self.sequence_editor,
            )
            return
        self.sequence_steps = imported_steps
        self._render_sequence_rows(0)

    def _render_sequence_rows(self, selected_index=None):
        if self.sequence_editor is None:
            return
        children = self.sequence_tree.get_children()
        if children:
            self.sequence_tree.delete(*children)
        t = TEXT[self.language.get()]
        for index, step in enumerate(self.sequence_steps):
            if step["kind"] == "mouse":
                description = f'{t["mouse"]}: {t[step["button"]]}'
                if step.get("position") is not None:
                    description += " @ " + t["step_position_coords"].format(*step["position"])
            else:
                description = f'{t["keyboard"]}: {key_label(step["vk"])}'
            pause_display = (
                f'{step.get("pause_min_ms", step["pause_ms"])}–{step.get("pause_max_ms", step["pause_ms"])}'
                if step.get("variable_pause", False) else step["pause_ms"]
            )
            self.sequence_tree.insert(
                "", "end", iid=str(index),
                values=(index + 1, description, step["hold_ms"], pause_display),
            )
        self.sequence_selected_index = selected_index
        if selected_index is not None and 0 <= selected_index < len(self.sequence_steps):
            item = str(selected_index)
            self.sequence_tree.selection_set(item)
            self.sequence_tree.focus(item)
            self._load_sequence_editor_step(selected_index)
        else:
            self.sequence_selected_index = None
            self._load_sequence_editor_step(None)
        self.sequence_count_label.configure(text=str(len(self.sequence_steps)))

    def _load_sequence_editor_step(self, index):
        has_selection = index is not None and 0 <= index < len(self.sequence_steps)
        if not has_selection:
            self.sequence_mouse_frame.grid_remove()
            self.sequence_key_frame.grid_remove()
            self.sequence_hold.set("")
            self.sequence_pause.set("")
            self.sequence_pause_max.set("")
            self.sequence_pause_variable.set(False)
            self._refresh_sequence_pause_widgets()
            for widget in (self.sequence_hold_entry, self.sequence_pause_entry,
                           self.sequence_pause_min_entry, self.sequence_pause_max_entry,
                           self.sequence_pause_variable_check,
                           self.sequence_apply_button, self.sequence_remove_button,
                           self.sequence_up_button, self.sequence_down_button,
                           self.sequence_position_button, self.sequence_clear_position_button):
                widget.state(["disabled"])
            self.sequence_position_display.set("")
            return

        step = self.sequence_steps[index]
        for widget in (self.sequence_hold_entry, self.sequence_pause_entry,
                       self.sequence_pause_min_entry, self.sequence_pause_max_entry,
                       self.sequence_pause_variable_check,
                       self.sequence_apply_button, self.sequence_remove_button,
                       self.sequence_up_button, self.sequence_down_button,
                       self.sequence_position_button, self.sequence_clear_position_button):
            widget.state(["!disabled"])
        self.sequence_hold.set(str(step["hold_ms"]))
        variable_pause = step.get("variable_pause", False)
        pause_min = step.get("pause_min_ms", step["pause_ms"]) if variable_pause else step["pause_ms"]
        pause_max = step.get("pause_max_ms", step["pause_ms"]) if variable_pause else step["pause_ms"]
        self.sequence_pause.set(str(pause_min))
        self.sequence_pause_max.set(str(pause_max))
        self.sequence_pause_variable.set(variable_pause)
        self._refresh_sequence_pause_widgets()
        self.sequence_button_box.set(TEXT[self.language.get()][step["button"]])
        self.sequence_key_value.configure(text=key_label(step["vk"]))
        if step["kind"] == "mouse":
            position = step.get("position")
            self.sequence_position_display.set(
                self.t("step_position_coords").format(*position)
                if position is not None else self.t("step_position_none")
            )
            self.sequence_mouse_frame.grid(row=0, column=0, columnspan=2, sticky="w")
            self.sequence_clear_position_button.state(["!disabled"] if position is not None else ["disabled"])
            self.sequence_key_frame.grid_remove()
        else:
            self.sequence_position_display.set("")
            self.sequence_key_frame.grid(row=0, column=0, columnspan=2, sticky="w")
            self.sequence_mouse_frame.grid_remove()
        self.sequence_up_button.state(["disabled"] if index == 0 else ["!disabled"])
        self.sequence_down_button.state(["disabled"] if index == len(self.sequence_steps) - 1 else ["!disabled"])

    def _refresh_sequence_pause_widgets(self):
        if self.sequence_pause_variable.get():
            self.sequence_pause_entry.grid_remove()
            self.sequence_pause_range_frame.grid(row=2, column=1, sticky="w")
        else:
            self.sequence_pause_range_frame.grid_remove()
            self.sequence_pause_entry.grid(row=2, column=1, sticky="ew")

    def _toggle_sequence_pause_variable(self):
        index = self.sequence_selected_index
        if index is None or not 0 <= index < len(self.sequence_steps):
            self.sequence_pause_variable.set(False)
            return
        step = self.sequence_steps[index]
        if self.sequence_pause_variable.get():
            current = self.sequence_pause.get().strip() or str(step.get("pause_ms", 100))
            self.sequence_pause.set(str(current))
            self.sequence_pause_max.set(str(current))
        else:
            self.sequence_pause.set(self.sequence_pause.get().strip() or "0")
        self._refresh_sequence_pause_widgets()

    def _sequence_selection_changed(self, _event=None):
        if self.sequence_editor is None:
            return
        selection = self.sequence_tree.selection()
        if not selection:
            return
        new_index = int(selection[0])
        old_index = self.sequence_selected_index
        if old_index == new_index:
            return
        if old_index is not None and not self._apply_sequence_editor_values(refresh=False):
            old_item = str(old_index)
            self.sequence_tree.selection_set(old_item)
            self.sequence_tree.focus(old_item)
            return
        self.sequence_selected_index = new_index
        self._load_sequence_editor_step(new_index)

    def _apply_sequence_editor_values(self, refresh=True):
        index = self.sequence_selected_index
        if index is None or not 0 <= index < len(self.sequence_steps):
            return True
        try:
            hold_ms = int(self.sequence_hold.get().strip())
            pause_variable = self.sequence_pause_variable.get()
            if pause_variable:
                pause_min_ms = int(self.sequence_pause.get().strip())
                pause_max_ms = int(self.sequence_pause_max.get().strip())
                if not (0 <= pause_min_ms <= pause_max_ms <= 3_600_000):
                    raise ValueError
                pause_ms = pause_min_ms
            else:
                pause_ms = int(self.sequence_pause.get().strip())
                pause_min_ms = pause_max_ms = pause_ms
            if not (0 <= hold_ms <= 3_600_000 and 0 <= pause_ms <= 3_600_000):
                raise ValueError
        except ValueError:
            messagebox.showerror(
                self.t("sequence_editor"), self.t("bad_sequence_timing"),
                parent=self.sequence_editor or self.root,
            )
            return False
        step = self.sequence_steps[index]
        step["hold_ms"], step["pause_ms"] = hold_ms, pause_ms
        step["variable_pause"] = pause_variable
        step["pause_min_ms"], step["pause_max_ms"] = pause_min_ms, pause_max_ms
        if step["kind"] == "mouse":
            values = TEXT[self.language.get()]
            step["button"] = next(
                key for key in ("left", "right", "middle")
                if self.sequence_button_display.get() == values[key]
            )
            description = f'{values["mouse"]}: {values[step["button"]]}'
        else:
            values = TEXT[self.language.get()]
            description = f'{values["keyboard"]}: {key_label(step["vk"])}'
        item = str(index)
        if self.sequence_tree.exists(item):
            pause_display = f"{pause_min_ms}–{pause_max_ms}" if pause_variable else pause_ms
            self.sequence_tree.item(
                item, values=(index + 1, description, hold_ms, pause_display),
            )
        if refresh:
            self._render_sequence_rows(index)
        return True

    def _add_sequence_step(self, kind):
        if not self._apply_sequence_editor_values():
            return
        self.sequence_steps.append({
            "kind": kind,
            "button": self.mouse_button.get(),
            "vk": self.target_vk,
            "hold_ms": 0,
            "pause_ms": 100,
            "variable_pause": False,
            "pause_min_ms": 100,
            "pause_max_ms": 100,
        })
        self._render_sequence_rows(len(self.sequence_steps) - 1)

    def _remove_sequence_step(self):
        index = self.sequence_selected_index
        if index is None or not self._apply_sequence_editor_values():
            return
        self.sequence_steps.pop(index)
        self._render_sequence_rows(min(index, len(self.sequence_steps) - 1) if self.sequence_steps else None)

    def _move_sequence_step(self, offset):
        index = self.sequence_selected_index
        if index is None or not self._apply_sequence_editor_values():
            return
        new_index = index + offset
        if not 0 <= new_index < len(self.sequence_steps):
            return
        self.sequence_steps[index], self.sequence_steps[new_index] = self.sequence_steps[new_index], self.sequence_steps[index]
        self._render_sequence_rows(new_index)

    def _close_sequence_editor(self):
        if not self._apply_sequence_editor_values():
            return
        if self.capture_kind == "sequence":
            self._cancel_capture()
        dialog = self.sequence_editor
        self.sequence_editor = None
        self.sequence_selected_index = None
        if dialog is not None:
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

    def _begin_capture(self, kind: str):
        if kind == "sequence":
            if self.sequence_selected_index is None or not self._apply_sequence_editor_values():
                return
            self.sequence_capture_index = self.sequence_selected_index
        self.stop()
        self.capture_kind = kind
        self._refresh_capture_buttons()
        if self.capture_timeout:
            self.root.after_cancel(self.capture_timeout)
        self.capture_timeout = self.root.after(10000, self._cancel_capture)
        if kind == "sequence" and self.sequence_editor is not None:
            self.sequence_editor.focus_set()
        else:
            self._clear_focus()

    def _cancel_capture(self):
        if self.capture_timeout is not None:
            try:
                self.root.after_cancel(self.capture_timeout)
            except tk.TclError:
                pass
            self.capture_timeout = None
        self.capture_kind = None
        self.sequence_capture_index = None
        self._refresh_capture_buttons()

    def _refresh_capture_buttons(self):
        t = self.t("capture_hotkey" if self.capture_kind == "hotkey" else "capture_key")
        self.hotkey_capture.configure(text=t if self.capture_kind == "hotkey" else self.t("set_hotkey"))
        self.key_capture.configure(text=t if self.capture_kind == "target" else self.t("capture"))
        if self.sequence_editor is not None:
            self.sequence_capture_button.configure(
                text=t if self.capture_kind == "sequence" else self.t("capture")
            )
        self.compact_hotkey_capture.configure(
            text=t if self.capture_kind == "hotkey" else self.t("set_hotkey")
        )
        self.compact_key_capture.configure(
            text=t if self.capture_kind == "target" else self.t("capture")
        )

    def _toggle_position(self, _event=None):
        if self.position_picker:
            self._cancel_position_pick()
        self.stop()
        self.position_enabled = not self.position_enabled
        self._refresh_repeat_mode()
        self._refresh_status()
        self._clear_focus()

    def _begin_position_pick(self):
        self._start_position_pick()

    def _begin_sequence_position_pick(self):
        index = self.sequence_selected_index
        if index is None or not 0 <= index < len(self.sequence_steps):
            return
        if self.sequence_steps[index].get("kind") != "mouse" or not self._apply_sequence_editor_values():
            return
        self.position_capture_index = index
        self._start_position_pick()

    def _clear_sequence_position(self):
        index = self.sequence_selected_index
        if index is None or not self._apply_sequence_editor_values():
            return
        self.sequence_steps[index]["position"] = None
        self._render_sequence_rows(index)

    def _start_position_pick(self):
        if self.closing or self.position_picker:
            self.position_capture_index = None
            return
        self.stop()
        if self.capture_kind:
            self._cancel_capture()
        if self.position_capture_index is not None and self.sequence_editor is not None:
            try:
                self.sequence_editor.grab_release()
            except tk.TclError:
                pass
        self.position_picker = True
        self.position_capture_requested.set()
        self.status.set(self.t("position_hint"))
        try:
            self.position_hook = MousePositionHook(
                lambda x, y: self.incoming_events.put(("position", x, y))
            )
            self.root.iconify()
            self.position_timeout = self.root.after(30_000, self._cancel_position_pick)
        except (OSError, RuntimeError) as error:
            self._end_position_pick(restore_window=True)
            messagebox.showerror(self.t("title"), self.t("position_error").format(error), parent=self.root)
            self._refresh_status()

    def _end_position_pick(self, restore_window: bool):
        self.position_picker = False
        self.position_capture_requested.clear()
        if self.position_timeout is not None:
            try:
                self.root.after_cancel(self.position_timeout)
            except tk.TclError:
                pass
            self.position_timeout = None
        hook = self.position_hook
        self.position_hook = None
        if hook is not None:
            hook.close()
        capture_index = self.position_capture_index
        self.position_capture_index = None
        if restore_window and not self.closing:
            self.root.deiconify()
            self.root.lift()
            if capture_index is not None and self.sequence_editor is not None:
                try:
                    self.sequence_editor.grab_set()
                    self.sequence_editor.lift()
                except tk.TclError:
                    pass

    def _cancel_position_pick(self):
        if not self.position_picker:
            return
        self._end_position_pick(restore_window=True)
        self._refresh_status()

    def _finish_position_pick(self, x: int, y: int):
        if not self.position_picker:
            return
        capture_index = self.position_capture_index
        self._end_position_pick(restore_window=True)
        if capture_index is not None and capture_index < len(self.sequence_steps):
            self.sequence_steps[capture_index]["position"] = (x, y)
            if self.sequence_editor is not None:
                self._render_sequence_rows(capture_index)
        else:
            self.position_coordinates = (x, y)
            self._refresh_position_controls()
        self._refresh_status()

    def _target_selected(self, _event=None):
        self.stop()
        localized = self.target_display.get()
        self.target.set("mouse" if localized == TEXT[self.language.get()]["mouse"] else "keyboard")
        self._refresh_target()
        self._clear_focus()

    def _mouse_button_selected(self, _event=None):
        self.stop()
        values = TEXT[self.language.get()]
        self.mouse_button.set(next(k for k in ("left", "right", "middle") if self.button_display.get() == values[k]))
        self._refresh_target()
        self._clear_focus()

    def _action_selected(self, _event=None):
        self.stop()
        localized = self.action_display.get()
        self.action.set("tap" if localized == TEXT[self.language.get()]["tap"] else "hold")
        if self.action.get() == "hold" and not self.sequence_enabled and self.limit_mode.get() == "count":
            self.limit_mode.set("duration")
            self.limit_value.set("10000")
        elif self.action.get() == "tap" and self.limit_mode.get() == "duration":
            self.limit_mode.set("count")
            self.limit_value.set("10")
        self._refresh_action()
        self._refresh_limit_controls()
        self._refresh_repeat_mode()
        self._clear_focus()

    def _clear_focus(self):
        if not self.closing:
            owner = self.sequence_editor if self.capture_kind == "sequence" and self.sequence_editor is not None else self.root
            owner.after_idle(owner.focus_set)

    @staticmethod
    def _valid_numeric_text(proposed: str) -> bool:
        return len(proposed) <= 7 and (not proposed or (proposed.isascii() and proposed.isdigit()))

    def _clear_focus_on_non_editable_click(self, event):
        if self.sequence_editor is not None and event.widget.winfo_toplevel() is self.sequence_editor:
            return
        if isinstance(event.widget, (ttk.Entry, ttk.Combobox)):
            return
        focused = self.root.focus_get()
        if isinstance(focused, ttk.Entry):
            focused.selection_clear()
        self._clear_focus()

    def _finish_entry(self, _event=None):
        self._clear_focus()
        return "break"

    @staticmethod
    def _clear_entry_selection(event):
        try:
            event.widget.selection_clear()
        except tk.TclError:
            pass

    def _refresh_action(self):
        lang = self.language.get()
        self.action_display.set(TEXT[lang][self.action.get()])
        self.compact_action_box.configure(values=(TEXT[lang]["tap"], TEXT[lang]["hold"]))
        state = ["disabled"] if self.action.get() == "hold" else ["!disabled"]
        for widget in (self.interval_entry, self.interval_min_entry, self.interval_max_entry,
                       self.variable_interval_check, self.compact_interval_entry,
                       self.compact_interval_min_entry, self.compact_interval_max_entry,
                       self.compact_variable_check):
            widget.state(state)

    def _refresh_status(self):
        if self.position_picker:
            self.status.set(self.t("position_hint"))
        elif self.active and self.pending_delay_ms > 0:
            self.status.set(self.t("starting").format(self.pending_delay_ms, key_label(self.hotkey_vk)))
        else:
            state = "running" if self.active else "ready"
            self.status.set(self.t(state).format(key_label(self.hotkey_vk)))

    def _keyboard_event(self, vk: int, is_down: bool):
        self.incoming_events.put(("key", vk, is_down))
        # A stop request is thread-safe and avoids waiting for the UI's 25 ms event poll.
        # Capturing a key and the position picker retain their existing priority over the hotkey.
        if (
            is_down
            and vk == self.hotkey_vk
            and self.active
            and not self.capture_kind
            and not self.position_picker
            and self.sequence_editor is None
        ):
            worker = self.run_worker
            if worker is not None:
                worker.request_stop()
        return vk == 0x1B and is_down and self.position_capture_requested.is_set()

    def _drain_events(self):
        if self.closing:
            return
        while True:
            try:
                event = self.incoming_events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "position":
                self._finish_position_pick(event[1], event[2])
                continue
            if event[0] == "worker_started":
                if event[1] is self.run_worker and self.active:
                    self.pending_delay_ms = 0
                    self._refresh_status()
                continue
            if event[0] == "worker_finished":
                worker, error = event[1], event[2]
                if worker is self.run_worker:
                    self.run_worker = None
                    self.active = False
                    self.pending_delay_ms = 0
                    self._refresh_status()
                    if error is not None and not self.closing:
                        messagebox.showerror(
                            self.t("title"), self.t("send_error").format(error), parent=self.root,
                        )
                continue
            _, vk, is_down = event
            if is_down:
                if vk in self.down_keys:
                    continue
                self.down_keys.add(vk)
                if self.position_picker and vk == 0x1B:
                    self._cancel_position_pick()
                    continue
                if self.capture_kind and vk not in MODIFIER_KEYS:
                    kind = self.capture_kind
                    self.capture_kind = None
                    if self.capture_timeout:
                        self.root.after_cancel(self.capture_timeout)
                        self.capture_timeout = None
                    if vk == 0x1B:
                        if kind == "sequence":
                            self.sequence_capture_index = None
                        self._refresh_capture_buttons()
                    elif kind == "hotkey":
                        self.hotkey_vk = vk
                        self.hotkey_value.configure(text=key_label(vk))
                        self.compact_hotkey_value.configure(text=key_label(vk))
                        self._refresh_status()
                        self._refresh_capture_buttons()
                    elif kind == "sequence":
                        index = self.sequence_capture_index
                        self.sequence_capture_index = None
                        if index is not None and 0 <= index < len(self.sequence_steps):
                            self.sequence_steps[index]["vk"] = vk
                            self._render_sequence_rows(index)
                        self._refresh_capture_buttons()
                    else:
                        self.target_vk = vk
                        self.key_value.configure(text=key_label(vk))
                        self.compact_key_value.configure(text=key_label(vk))
                        self._refresh_capture_buttons()
                    continue
                if vk == self.hotkey_vk and not self.position_picker and self.sequence_editor is None:
                    self.toggle()
            else:
                self.down_keys.discard(vk)
        self.root.after(25, self._drain_events)

    def toggle(self):
        if self.active:
            self.stop()
        else:
            self.start()

    def start(self):
        if self.active or self.closing:
            return
        try:
            delay = int(self.start_delay.get().strip())
            if not 0 <= delay <= 3_600_000:
                raise ValueError
        except ValueError:
            messagebox.showerror(self.t("title"), self.t("bad_delay"), parent=self.root)
            self.start_delay_entry.focus_set()
            return
        try:
            limit_value = int(self.limit_value.get().strip()) if self.limit_enabled.get() else 0
            if self.limit_enabled.get() and not 1 <= limit_value <= 3_600_000:
                raise ValueError
        except ValueError:
            messagebox.showerror(self.t("title"), self.t("bad_limit"), parent=self.root)
            self.limit_entry.focus_set()
            return
        if self.sequence_enabled:
            if not self.sequence_steps:
                messagebox.showerror(self.t("title"), self.t("empty_sequence"), parent=self.root)
                return
            try:
                for step in self.sequence_steps:
                    hold_ms = int(step["hold_ms"])
                    if step.get("variable_pause", False):
                        pause_min_ms = int(step.get("pause_min_ms", step["pause_ms"]))
                        pause_max_ms = int(step.get("pause_max_ms", step["pause_ms"]))
                    else:
                        pause_min_ms = pause_max_ms = int(step["pause_ms"])
                    if not (0 <= hold_ms <= 3_600_000 and 0 <= pause_min_ms <= pause_max_ms <= 3_600_000):
                        raise ValueError
            except (KeyError, TypeError, ValueError):
                messagebox.showerror(self.t("sequence_editor"), self.t("bad_sequence_timing"), parent=self.root)
                return
        elif self.action.get() == "tap":
            try:
                if self.variable_interval.get():
                    interval_min = int(self.interval_min.get().strip())
                    interval_max = int(self.interval_max.get().strip())
                    if not (1 <= interval_min <= interval_max <= 3_600_000):
                        raise ValueError
                else:
                    interval = int(self.interval.get().strip())
                    if not 1 <= interval <= 3_600_000:
                        raise ValueError
            except ValueError:
                messagebox.showerror(self.t("title"), self.t("bad_interval"), parent=self.root)
                (self.interval_min_entry if self.variable_interval.get() else self.interval_entry).focus_set()
                return
        needs_position = not self.sequence_enabled and self.target.get() == "mouse"
        if needs_position and self.position_enabled and self.position_coordinates is None:
            messagebox.showerror(self.t("title"), self.t("position_required"), parent=self.root)
            return
        variable_interval = self.variable_interval.get()
        if self.sequence_enabled or self.action.get() == "hold":
            interval = interval_min = interval_max = 100
            variable_interval = False
        elif variable_interval:
            interval_min = int(self.interval_min.get().strip())
            interval_max = int(self.interval_max.get().strip())
            interval = interval_min
        else:
            interval = int(self.interval.get().strip())
            interval_min = interval_max = interval
        steps = tuple({
            "kind": step["kind"],
            "button": step.get("button", "left"),
            "vk": int(step.get("vk", self.target_vk)),
            "hold_ms": int(step["hold_ms"]),
            "pause_ms": int(step["pause_ms"]),
            "variable_pause": bool(step.get("variable_pause", False)),
            "pause_min_ms": int(step.get("pause_min_ms", step["pause_ms"])),
            "pause_max_ms": int(step.get("pause_max_ms", step["pause_ms"])),
            "position": tuple(step["position"]) if step.get("position") is not None else None,
        } for step in self.sequence_steps) if self.sequence_enabled else ()
        config = {
            "initial_delay": delay,
            "target": self.target.get(),
            "button": self.mouse_button.get(),
            "vk": self.target_vk,
            "position": tuple(self.position_coordinates) if self.position_enabled and self.position_coordinates else None,
            "action": self.action.get(),
            "interval": interval,
            "variable_interval": variable_interval,
            "interval_min": interval_min,
            "interval_max": interval_max,
            "sequence": self.sequence_enabled,
            "steps": steps,
            "limit_mode": self.limit_mode.get() if self.limit_enabled.get() else None,
            "limit_value": limit_value,
        }
        worker = RepeaterWorker(config, self.incoming_events)
        self.active = True
        self.run_worker = worker
        self.pending_delay_ms = delay
        try:
            worker.start()
        except RuntimeError as error:
            self.run_worker = None
            self.active = False
            self.pending_delay_ms = 0
            messagebox.showerror(self.t("title"), self.t("send_error").format(error), parent=self.root)
            self._refresh_status()
            return
        self._refresh_status()

    def stop(self):
        worker = self.run_worker
        if not self.active and worker is None:
            self.pending_delay_ms = 0
            self._refresh_status()
            return
        self.active = False
        self.pending_delay_ms = 0
        if worker is not None:
            worker.request_stop()
            if worker is not threading.current_thread():
                worker.join()
            if self.run_worker is worker:
                self.run_worker = None
        self._refresh_status()
        if worker is not None and worker.error is not None and not self.closing:
            messagebox.showerror(
                self.t("title"), self.t("send_error").format(worker.error), parent=self.root,
            )

    def _emergency_release(self):
        worker = self.run_worker
        if worker is not None:
            worker.request_stop()
            if worker is not threading.current_thread():
                worker.join()

    def close(self):
        if self.closing:
            return
        self.closing = True
        self._cancel_position_pick()
        self.stop()
        self._emergency_release()
        try:
            self.hook.close()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    app = None
    try:
        app = AutoClicker(root)
        root.mainloop()
    finally:
        if app is not None:
            try:
                app._emergency_release()
                app.close()
            except Exception:
                # Preserve best-effort input release even if Tk has already
                # become unavailable while the event loop was unwinding.
                app._emergency_release()
                try:
                    app.hook.close()
                except Exception:
                    pass
                try:
                    root.destroy()
                except tk.TclError:
                    pass
        else:
            try:
                root.destroy()
            except tk.TclError:
                pass


if __name__ == "__main__":
    main()
