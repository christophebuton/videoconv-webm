#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
VideoConv WebM : convertisseur de vidéos en WebM et inspecteur de fichiers.

  - Conversion avec FFmpeg (VP8 ou VP9 pour l'image, Opus pour le son)
  - Inspection d'une vidéo avec mediainfo (badge « i » à côté de la source)
  - Menus « Fichier / Quitter » et « Aide / À propos... »

Dépendances : Python 3.8 ou plus, Tkinter, ffmpeg, mediainfo.
Fichier facultatif : videoconv-webm.png (icône), à côté de ce script.

Auteur  : Christophe Buton
Licence : MIT
"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import threading
import tkinter as tk
import webbrowser
from collections import deque
from dataclasses import dataclass
from tkinter import filedialog, messagebox, ttk


# =============================================================================
# Constantes
# =============================================================================
APP_NAME = "VideoConv WebM"
APP_VERSION = "0.50"
APP_AUTHOR = "Christophe Buton"
APP_URL = "https://github.com/christophebuton/videoconv-webm"
APP_DESCRIPTION = (
    "Convertit des vidéos au format WebM (VP8 / VP9, audio Opus) avec FFmpeg "
    "et affiche leurs caractéristiques techniques avec mediainfo."
)
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "videoconv-webm.png")

# Polices des menus et de la fenêtre « À propos »
FONT = ("DejaVu Sans", 12)
FONT_TITLE = ("DejaVu Sans", 16, "bold")
FONT_LINK = ("DejaVu Sans", 12, "underline")
ICON_SIZE = 96          # Taille maximale de l'icône dans « À propos » (pixels)

VIDEO_PATTERNS = "*.mp4 *.mkv *.avi *.mov *.webm *.wmv *.flv *.m4v *.ts *.mpg *.mpeg"
VIDEO_FILETYPES = [
    # Les majuscules sont ajoutées : sous Linux, le filtre distingue la casse
    ("Fichiers vidéo", f"{VIDEO_PATTERNS} {VIDEO_PATTERNS.upper()}"),
    ("Tous les fichiers", "*.*"),
]

LOG_REFRESH_MS = 100    # Intervalle de mise à jour du journal
LOG_MAX_LINES = 2000    # Nombre de lignes conservées dans le journal

# Lignes « clé=valeur » produites par l'option -progress de FFmpeg
PROGRESS_RE = re.compile(
    r"^(frame|fps|stream_\d+_\d+_\w+|bitrate|total_size|out_time(_us|_ms)?|"
    r"dup_frames|drop_frames|speed|progress)=(.*)$"
)
DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def default_video_dir() -> str:
    """Retourne ~/Vidéos (ou ~/Videos), avec repli sur le dossier personnel."""
    home = os.path.expanduser("~")
    for name in ("Vidéos", "Videos"):
        path = os.path.join(home, name)
        if os.path.isdir(path):
            return path
    return home


def initial_dir_for(path: str) -> str:
    """Dossier à ouvrir dans un sélecteur, d'après un chemin déjà saisi."""
    folder = os.path.dirname(path)
    return folder if folder and os.path.isdir(folder) else default_video_dir()


# =============================================================================
# Menu standard « Fichier / Aide » (issu de menu_standard.py)
# =============================================================================
@dataclass(frozen=True)
class AppInfo:
    """Informations affichées dans la fenêtre « À propos »."""

    name: str
    version: str
    author: str
    license: str = "MIT"
    url: str = ""               # Vide : pas de lien affiché
    description: str = ""       # Vide : pas de description affichée
    icon_path: str = ""         # Vide ou illisible : pas d'icône


class StandardMenu:
    """Barre de menus « Fichier / Aide » et fenêtre « À propos ».

    can_quit : fonction facultative appelée avant de fermer. Elle renvoie
    True pour autoriser la fermeture, False pour l'annuler.
    """

    def __init__(self, root, info, can_quit=None):
        self.root = root
        self.info = info
        self.can_quit = can_quit
        self.about_window = None        # Une seule fenêtre « À propos »

        self.icon = self._load_icon()
        if self.icon:
            # True : l'icône s'applique aussi aux fenêtres secondaires
            root.iconphoto(True, self.icon)

        self._build_menu()
        root.protocol("WM_DELETE_WINDOW", self.quit)

    def _load_icon(self):
        """Charge l'icône ; renvoie None si elle est absente ou illisible."""
        if not self.info.icon_path:
            return None
        try:
            return tk.PhotoImage(master=self.root, file=self.info.icon_path)
        except tk.TclError:
            return None

    def _build_menu(self):
        """Crée la barre de menus et le raccourci clavier."""
        menubar = tk.Menu(self.root, font=FONT)

        file_menu = tk.Menu(menubar, tearoff=False, font=FONT)
        file_menu.add_command(label="Quitter", accelerator="Ctrl+Q",
                              command=self.quit)
        menubar.add_cascade(label="Fichier", menu=file_menu)

        help_menu = tk.Menu(menubar, tearoff=False, font=FONT)
        help_menu.add_command(label="À propos...", command=self.show_about)
        menubar.add_cascade(label="Aide", menu=help_menu)

        self.root.config(menu=menubar)
        # q et Q : le raccourci fonctionne aussi avec le verrouillage majuscule
        for sequence in ("<Control-q>", "<Control-Q>"):
            self.root.bind_all(sequence, lambda _event: self.quit())

    def quit(self):
        """Ferme l'application, sauf si can_quit s'y oppose."""
        if self.can_quit and not self.can_quit():
            return
        self.root.destroy()

    def show_about(self):
        """Affiche (ou ramène au premier plan) la fenêtre « À propos »."""
        if self.about_window and self.about_window.winfo_exists():
            self.about_window.lift()
            self.about_window.focus_set()
            return

        info = self.info
        win = self.about_window = tk.Toplevel(self.root)
        win.title("À propos de " + info.name)
        win.resizable(False, False)
        win.transient(self.root)        # Reste au-dessus de la fenêtre principale

        body = ttk.Frame(win, padding=20)
        body.pack(fill="both", expand=True)

        def add_label(text, font=FONT, **pack_options):
            label = ttk.Label(body, text=text, font=font, wraplength=380,
                              justify="center")
            label.pack(**pack_options)

        if self.icon:
            # Réduction par un facteur entier (arrondi supérieur) si nécessaire
            largest = max(self.icon.width(), self.icon.height())
            factor = max(1, -(-largest // ICON_SIZE))
            small = self.icon.subsample(factor)
            label = ttk.Label(body, image=small)
            label.image = small         # Référence conservée, sinon image effacée
            label.pack(pady=(0, 10))

        add_label(info.name, FONT_TITLE)
        add_label("Version " + info.version, pady=(0, 10))
        if info.description:
            add_label(info.description, pady=(0, 10))
        add_label("Auteur : " + info.author)
        add_label("Licence : " + info.license)

        if info.url:                    # Lien cliquable, placé sous la licence
            link = ttk.Label(body, text=info.url, font=FONT_LINK,
                             foreground="#0563c1", cursor="hand2")
            link.pack(pady=(8, 0))
            link.bind("<Button-1>", lambda _event: webbrowser.open(info.url))

        close = ttk.Button(body, text="Fermer", command=win.destroy)
        close.pack(pady=(15, 0))
        close.focus_set()
        win.bind("<Escape>", lambda _event: win.destroy())
        win.bind("<Return>", lambda _event: win.destroy())


# =============================================================================
# Mise en forme des informations renvoyées par mediainfo
# =============================================================================
def format_size(size_bytes) -> str | None:
    """Taille en MiB, ou None si la valeur est absente."""
    try:
        return f"{float(size_bytes) / (1024 * 1024):.1f} MiB"
    except (TypeError, ValueError):
        return None


def format_duration(seconds) -> str | None:
    """Durée au format « 12 s 345 ms »."""
    try:
        total_ms = int(float(seconds) * 1000)
    except (TypeError, ValueError):
        return None
    sec, ms = divmod(total_ms, 1000)
    return f"{sec} s {ms:03d} ms"


def format_kbps(bps) -> str | None:
    """Débit en kb/s, avec une espace comme séparateur de milliers."""
    try:
        kbps = round(float(bps) / 1000)
    except (TypeError, ValueError):
        return None
    return f"{kbps:,} kb/s".replace(",", " ")


def format_aspect(value) -> str:
    """Traduit un rapport d'image décimal (1.778) en notation usuelle (16:9)."""
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        return str(value)
    for label, reference in (("16:9", 16 / 9), ("4:3", 4 / 3), ("21:9", 21 / 9),
                             ("9:16", 9 / 16), ("1:1", 1.0)):
        if abs(ratio - reference) < 0.01:
            return label
    return f"{ratio:.2f}:1"


def codec_name(track: dict) -> str:
    """Nom du codec suivi de son profil, sans afficher les valeurs absentes."""
    return " ".join(filter(None, (track.get("Format"), track.get("Format_Profile"))))


def format_general(general: dict, videos: list, audios: list) -> str:
    """Bloc « General » : conteneur, taille, durée et liste des flux."""
    lines = ["General"]

    container = general.get("Format")
    if container and general.get("Format_Profile"):
        container = f"{container} ({general['Format_Profile']})"
    meta = ", ".join(filter(None, (format_size(general.get("FileSize")),
                                   format_duration(general.get("Duration")))))
    summary = ": ".join(filter(None, (container, meta)))

    application = general.get("Encoded_Application")
    if application:
        summary = f"{summary}  Writing application: {application}".strip()
    if summary:
        lines.append(summary)

    if videos:
        names = ", ".join(filter(None, (v.get("Format") for v in videos)))
        lines.append(f"{len(videos)} Video stream: {names}")
    if audios:
        names = ", ".join(filter(None, (codec_name(a) for a in audios)))
        lines.append(f"{len(audios)} Audio stream: {names}")
    return "\n".join(lines)


def format_video(video: dict, general: dict) -> str:
    """Bloc « Video » : débit, dimensions, cadence, codec et bibliothèque."""
    parts = []
    bitrate = format_kbps(video.get("BitRate"))
    if bitrate:
        parts.append(bitrate)

    width, height = video.get("Width"), video.get("Height")
    if width and height:
        aspect = video.get("DisplayAspectRatio_String")
        if not aspect and video.get("DisplayAspectRatio"):
            aspect = format_aspect(video["DisplayAspectRatio"])
        parts.append(f"{width}*{height} ({aspect})" if aspect else f"{width}*{height}")

    if video.get("FrameRate"):
        parts.append(f"at {video['FrameRate']} FPS")

    codec = video.get("Format") or ""
    if codec and video.get("Format_Profile"):
        codec = f"{codec} ({video['Format_Profile']})"
    ref_frames = video.get("Format_Settings_RefFrames")
    extras = [x for x in (video.get("ScanType"),
                          f"{ref_frames} Ref Frames" if ref_frames else None) if x]
    if codec:
        parts.append(f"{codec} ({' / '.join(extras)})" if extras else codec)

    lines = ["Video"]
    if parts:
        lines.append(", ".join(parts))
    library = (video.get("Encoded_Library_Name")
               or general.get("Encoded_Library_Settings"))
    if library:
        lines.append(str(library))
    return "\n".join(lines)


def format_audio(audio: dict) -> str:
    """Bloc « Audio » : langue, débit, fréquence, canaux et codec."""
    parts = []
    language = audio.get("Language_String") or audio.get("Language")
    if language:
        parts.append(str(language))
    bitrate = format_kbps(audio.get("BitRate"))
    if bitrate:
        parts.append(bitrate)

    rate = audio.get("SamplingRate")
    if rate:
        try:
            parts.append(f"{float(rate) / 1000:.1f} kHz")
        except (TypeError, ValueError):
            parts.append(str(rate))
    if audio.get("Channels"):
        parts.append(f"{audio['Channels']} channels")
    if codec_name(audio):
        parts.append(codec_name(audio))

    lines = ["Audio"]
    if parts:
        lines.append(", ".join(parts))
    if audio.get("Encoded_Library_Name"):
        lines.append(str(audio["Encoded_Library_Name"]))
    return "\n".join(lines)


def format_summary(data: dict) -> str:
    """Construit le résumé complet à partir du JSON de mediainfo."""
    tracks = (data.get("media") or {}).get("track", [])
    general = next((t for t in tracks if t.get("@type") == "General"), {})
    videos = [t for t in tracks if t.get("@type") == "Video"]
    audios = [t for t in tracks if t.get("@type") == "Audio"]

    blocks = [format_general(general, videos, audios)]
    blocks += [format_video(v, general) for v in videos]
    blocks += [format_audio(a) for a in audios]
    return "\n\n".join(blocks)


# =============================================================================
# Fenêtre d'inspection (mediainfo)
# =============================================================================
class VideoInspectorWindow(tk.Toplevel):
    """Fenêtre d'inspection vidéo basée sur mediainfo."""

    def __init__(self, parent: tk.Misc, initial_path: str | None = None) -> None:
        super().__init__(parent)
        self.title(f"Inspecteur Vidéo — {APP_NAME}")
        self.geometry("760x440")
        self.minsize(600, 320)

        # File par laquelle le fil d'analyse transmet son résultat à Tkinter
        self._results: queue.Queue = queue.Queue()
        self._request_id = 0        # Permet d'ignorer une analyse périmée
        self._build_ui()

        if initial_path:
            self.inspect_file(initial_path)

    def _build_ui(self) -> None:
        container = ttk.Frame(self, padding=12)
        container.pack(fill=tk.BOTH, expand=True)

        top_bar = ttk.Frame(container)
        top_bar.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(top_bar, text="Ouvrir une vidéo…",
                   command=self.open_file).pack(side=tk.LEFT)
        self.path_var = tk.StringVar(value="Aucun fichier sélectionné")
        ttk.Label(top_bar, textvariable=self.path_var, anchor="e").pack(
            side=tk.RIGHT, fill=tk.X, expand=True, padx=(12, 0))

        text_frame = ttk.Frame(container)
        text_frame.pack(fill=tk.BOTH, expand=True)
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(0, weight=1)

        self.info_text = tk.Text(text_frame, wrap=tk.WORD, font=("Sans", 10),
                                 state=tk.DISABLED, relief=tk.SOLID,
                                 borderwidth=1, padx=10, pady=8)
        scroll_y = ttk.Scrollbar(text_frame, orient=tk.VERTICAL,
                                 command=self.info_text.yview)
        self.info_text.configure(yscrollcommand=scroll_y.set)
        self.info_text.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")

        self.status_var = tk.StringVar(value="Prêt")
        ttk.Label(container, textvariable=self.status_var).pack(fill=tk.X, pady=(8, 0))

    def open_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="Choisir une vidéo",
            initialdir=default_video_dir(), filetypes=VIDEO_FILETYPES)
        if path:
            self.inspect_file(path)

    def inspect_file(self, path: str) -> None:
        """Lance l'analyse dans un fil séparé pour ne pas figer la fenêtre."""
        self._request_id += 1
        self.path_var.set(os.path.basename(path))
        self.status_var.set("Analyse en cours…")
        threading.Thread(target=self._analyze, args=(self._request_id, path),
                         daemon=True).start()
        self._poll(self._request_id)

    def _analyze(self, request_id: int, path: str) -> None:
        """Fil secondaire : aucun appel à Tkinter ici."""
        try:
            proc = subprocess.run(
                ["mediainfo", "--Output=JSON", path], capture_output=True,
                encoding="utf-8", errors="replace", check=True)
            result = (True, format_summary(json.loads(proc.stdout)))
        except FileNotFoundError:
            result = (False, "mediainfo n'est pas installé ou absent du PATH.")
        except subprocess.CalledProcessError as exc:
            result = (False, exc.stderr.strip() or f"Code de retour {exc.returncode}")
        except Exception as exc:  # noqa: BLE001
            result = (False, str(exc))
        self._results.put((request_id, *result))

    def _poll(self, request_id: int) -> None:
        """Attend le résultat de la demande la plus récente."""
        if request_id != self._request_id:
            return
        while not self._results.empty():
            done_id, success, text = self._results.get()
            if done_id == request_id:
                self._show_result(success, text)
                return
        self.after(LOG_REFRESH_MS, self._poll, request_id)

    def _show_result(self, success: bool, text: str) -> None:
        self.info_text.configure(state=tk.NORMAL)
        self.info_text.delete("1.0", tk.END)
        if success:
            self.info_text.insert("1.0", text)
        self.info_text.configure(state=tk.DISABLED)
        self.status_var.set("Terminé" if success else "Erreur")
        if not success:
            messagebox.showerror("Erreur mediainfo", text, parent=self)


# =============================================================================
# Fenêtre principale (conversion FFmpeg)
# =============================================================================
class WebMConverterApp:
    """Fenêtre principale du convertisseur."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title(f"{APP_NAME} — Convertisseur & Inspecteur")
        root.geometry("700x620")
        root.minsize(580, 500)

        self.style = ttk.Style()
        self.style.theme_use("clam")

        self.menu = StandardMenu(
            root,
            AppInfo(name=APP_NAME, version=APP_VERSION, author=APP_AUTHOR,
                    url=APP_URL, description=APP_DESCRIPTION,
                    icon_path=ICON_PATH),
            can_quit=self.confirm_quit,
        )

        # État de la conversion en cours
        self.process: subprocess.Popen | None = None
        self.converting = False
        self.cancelled = False
        self.events: queue.Queue = queue.Queue()
        self.inspector_win: VideoInspectorWindow | None = None

        self.max_threads = os.cpu_count() or 4
        self.input_file = tk.StringVar()
        self.output_file = tk.StringVar()
        self.threads = tk.StringVar(value=str(self.max_threads))
        self.fps = tk.StringVar(value="25")
        self.resolution = tk.StringVar(value="640x360")
        self.video_codec = tk.StringVar(value="libvpx")
        self.bitrate = tk.StringVar(value="400k")
        self.bt = tk.StringVar(value="100k")
        self.audio_channels = tk.StringVar(value="2")
        self.audio_bitrate = tk.StringVar(value="128k")
        self.vbr_mode = tk.StringVar(value="on")
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_text = tk.StringVar(value="0 %")

        self._build_ui()

    # --- Construction de l'interface ----------------------------------------
    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=15)
        main.pack(fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)      # Seul le journal s'agrandit
        self._build_file_section(main)
        self._build_params_section(main)
        self._build_action_section(main)
        self._build_log_section(main)

    def _build_file_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text=" Fichiers ", padding=10)
        frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        frame.columnconfigure(1, weight=1)

        source = ttk.Frame(frame)
        source.grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Label(source, text="Source :").pack(side=tk.LEFT)
        self._create_info_badge(source).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(frame, text="Destination :").grid(row=1, column=0, sticky=tk.W, pady=4)

        rows = ((self.input_file, self.browse_input),
                (self.output_file, self.browse_output))
        for row, (variable, command) in enumerate(rows):
            ttk.Entry(frame, textvariable=variable).grid(
                row=row, column=1, sticky="ew", padx=5, pady=4)
            ttk.Button(frame, text="Parcourir...", command=command).grid(
                row=row, column=2, pady=4)

    def _create_info_badge(self, parent: tk.Misc) -> tk.Canvas:
        """Badge circulaire bleu avec un « i » blanc : ouvre l'inspecteur."""
        badge = tk.Canvas(parent, width=20, height=20, highlightthickness=0,
                          bd=0, cursor="hand2",
                          bg=self.style.lookup("TFrame", "background"))
        badge.create_oval(2, 2, 18, 18, fill="#1a73e8", outline="#1a73e8")
        badge.create_text(10, 10, text="i", fill="#ffffff",
                          font=("Sans", 10, "bold"))
        badge.bind("<Button-1>", lambda _event: self.open_inspector())
        return badge

    def _build_params_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text=" Paramètres d'encodage ", padding=10)
        frame.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(3, weight=1)

        threads = sorted({n for n in (1, 2, 4, 6, 8, 12, 16, 24, 32)
                          if n <= self.max_threads} | {self.max_threads})

        # (ligne, colonne, libellé, variable, valeurs, saisie libre autorisée)
        fields = (
            (0, 0, f"Threads (-threads, max : {self.max_threads}) :",
             self.threads, threads, False),
            (0, 2, "Images/s (-r) :", self.fps,
             (15, 24, 25, 30, 50, 60), True),
            (1, 0, "Résolution (-s) :", self.resolution,
             ("640x360", "854x480", "1280x720", "1920x1080"), True),
            (1, 2, "Canaux audio (-ac) :", self.audio_channels, (1, 2, 6), False),
            (2, 0, "Bitrate vidéo (-b:v) :", self.bitrate,
             [f"{v}k" for v in range(400, 1001, 100)], True),
            (2, 2, "Débit audio Opus (-b:a) :", self.audio_bitrate,
             ("64k", "96k", "128k", "160k", "192k", "256k"), True),
            (3, 0, "Tolérance bitrate (-bt) :", self.bt,
             [f"{v}k" for v in range(0, 1001, 100)], True),
            (3, 2, "Codec vidéo (-c:v) :", self.video_codec,
             ("libvpx", "libvpx-vp9"), False),
            (4, 2, "Mode VBR Opus (-vbr) :", self.vbr_mode,
             ("on", "constrained", "off"), False),
        )
        for row, column, label, variable, values, editable in fields:
            ttk.Label(frame, text=label).grid(
                row=row, column=column, sticky=tk.W, pady=4, padx=(0, 6))
            ttk.Combobox(
                frame, textvariable=variable, values=list(values), width=12,
                state="normal" if editable else "readonly",
            ).grid(row=row, column=column + 1, sticky="ew", pady=4,
                   padx=(0, 20) if column == 0 else 0)

    def _build_action_section(self, parent: ttk.Frame) -> None:
        frame = ttk.Frame(parent)
        frame.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        frame.columnconfigure(2, weight=1)

        self.convert_btn = ttk.Button(frame, text="Convertir en WebM",
                                      command=self.start_conversion)
        self.convert_btn.grid(row=0, column=0, padx=(0, 10))
        self.cancel_btn = ttk.Button(frame, text="Annuler",
                                     command=self.cancel_conversion,
                                     state=tk.DISABLED)
        self.cancel_btn.grid(row=0, column=1, padx=(0, 15))
        ttk.Progressbar(frame, mode="determinate", maximum=100.0,
                        variable=self.progress_var).grid(row=0, column=2, sticky="ew")
        ttk.Label(frame, textvariable=self.progress_text, width=6,
                  anchor=tk.E).grid(row=0, column=3, padx=(8, 0))

    def _build_log_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text=" Journal FFmpeg ", padding=5)
        frame.grid(row=3, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        self.log_text = tk.Text(frame, height=10, wrap=tk.WORD, state=tk.DISABLED,
                                bg="#1e1e1e", fg="#d4d4d4", font=("Consolas", 9))
        scrollbar = ttk.Scrollbar(frame, orient=tk.VERTICAL,
                                  command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

    # --- Actions de l'interface ---------------------------------------------
    def open_inspector(self) -> None:
        source = self.input_file.get().strip()
        path = source if os.path.isfile(source) else None

        if self.inspector_win is None or not self.inspector_win.winfo_exists():
            self.inspector_win = VideoInspectorWindow(self.root, path)
            return
        self.inspector_win.deiconify()
        self.inspector_win.lift()
        self.inspector_win.focus_force()
        if path:
            self.inspector_win.inspect_file(path)

    def browse_input(self) -> None:
        path = filedialog.askopenfilename(
            title="Sélectionner une vidéo", filetypes=VIDEO_FILETYPES,
            initialdir=initial_dir_for(self.input_file.get().strip()))
        if not path:
            return
        self.input_file.set(path)
        base, extension = os.path.splitext(path)
        # Une source déjà en .webm ne doit pas être sa propre destination
        suffix = "_converti" if extension.lower() == ".webm" else ""
        self.output_file.set(f"{base}{suffix}.webm")

    def browse_output(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Enregistrer sous...", defaultextension=".webm",
            filetypes=[("Vidéo WebM", "*.webm")],
            initialdir=initial_dir_for(self.output_file.get().strip()),
            confirmoverwrite=False)     # La confirmation a lieu à la conversion
        if path:
            self.output_file.set(path)

    def log(self, message: str) -> None:
        """Ajoute du texte au journal et supprime les lignes les plus anciennes."""
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.delete("1.0", f"end-{LOG_MAX_LINES}l")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _set_progress(self, percent: float) -> None:
        percent = max(0.0, min(100.0, percent))
        self.progress_var.set(percent)
        self.progress_text.set(f"{percent:.0f} %")

    def _set_busy(self, busy: bool) -> None:
        self.converting = busy
        self.convert_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)

    # --- Conversion ----------------------------------------------------------
    def _build_command(self, source: str, target: str) -> list[str]:
        """Assemble la ligne de commande FFmpeg d'après les paramètres choisis."""
        codec = self.video_codec.get()
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-y",
            "-nostats", "-progress", "pipe:1",     # Progression lisible par programme
            "-i", source,
            "-threads", self.threads.get(),
            "-r", self.fps.get().strip(),
            "-s", self.resolution.get().strip(),
            "-c:v", codec,
            "-b:v", self.bitrate.get().strip(),
        ]
        if codec == "libvpx-vp9":
            cmd += ["-row-mt", "1"]     # VP9 : répartit le calcul sur les threads

        bt = self.bt.get().strip()
        if bt and (codec == "libvpx" or bt != "0k"):
            cmd += ["-bt", bt]

        cmd += [
            "-c:a", "libopus",
            "-b:a", self.audio_bitrate.get().strip(),
            "-vbr", self.vbr_mode.get(),
            "-ac", self.audio_channels.get(),
            "-f", "webm",               # Format imposé, quel que soit le nom
            target,
        ]
        return cmd

    def start_conversion(self) -> None:
        source = self.input_file.get().strip()
        target = self.output_file.get().strip()

        if not os.path.isfile(source):
            messagebox.showerror("Erreur", "Veuillez sélectionner un fichier vidéo source valide.")
            return
        if not target:
            messagebox.showerror("Erreur", "Veuillez spécifier un fichier de destination.")
            return
        if os.path.exists(target):
            if os.path.samefile(source, target):
                messagebox.showerror("Erreur", "La destination doit être différente de la source.")
                return
            if not messagebox.askyesno(
                    "Fichier existant",
                    f"« {os.path.basename(target)} » existe déjà. Le remplacer ?"):
                return

        # FFmpeg écrit dans un fichier temporaire : une annulation ou un échec
        # ne laisse pas de vidéo tronquée et n'abîme pas un fichier existant.
        partial = target + ".part"
        cmd = self._build_command(source, partial)

        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)
        self.log("Commande exécutée :\n" + shlex.join(cmd) + "\n" + "-" * 50)
        self._set_progress(0.0)

        try:
            self.process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding="utf-8", errors="replace")
        except FileNotFoundError:
            self.log("ERREUR : ffmpeg n'est pas installé ou n'est pas dans le PATH.")
            messagebox.showerror("Erreur", "ffmpeg est introuvable sur votre système.")
            return
        except OSError as exc:
            self.log(f"ERREUR : {exc}")
            messagebox.showerror("Erreur", str(exc))
            return

        self.cancelled = False
        self.events = queue.Queue()
        self._set_busy(True)
        threading.Thread(target=self._read_output,
                         args=(self.process, self.events), daemon=True).start()
        self._poll_events(partial, target, None, deque(maxlen=LOG_MAX_LINES))

    @staticmethod
    def _read_output(process: subprocess.Popen, events: queue.Queue) -> None:
        """Fil secondaire : lit la sortie de FFmpeg, sans toucher à Tkinter."""
        for line in process.stdout:
            events.put(line.rstrip())
        process.wait()
        events.put(None)            # Marqueur de fin

    def _poll_events(self, partial: str, target: str,
                     duration: float | None, pending: deque) -> None:
        """Traite par paquets les lignes reçues : l'interface reste fluide."""
        finished = False
        position = None

        while not self.events.empty():
            line = self.events.get()
            if line is None:
                finished = True
                break
            progress = PROGRESS_RE.match(line)
            if progress:            # Ligne technique : non recopiée au journal
                if progress.group(1) == "out_time_us" and progress.group(3).isdigit():
                    position = int(progress.group(3)) / 1_000_000
                continue
            if duration is None:
                match = DURATION_RE.search(line)
                if match:
                    hours, minutes, seconds = match.groups()
                    duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
            pending.append(line)

        if pending:
            self.log("\n".join(pending))
            pending.clear()
        if duration and position is not None:
            self._set_progress(100.0 * position / duration)

        if finished:
            self._finish(partial, target)
        else:
            self.root.after(LOG_REFRESH_MS, self._poll_events,
                            partial, target, duration, pending)

    def _finish(self, partial: str, target: str) -> None:
        """Valide ou supprime le fichier produit, puis informe l'utilisateur."""
        returncode = self.process.returncode
        self.process = None
        self._set_busy(False)

        error = None
        if returncode == 0 and not self.cancelled:
            try:
                os.replace(partial, target)
            except OSError as exc:
                error = str(exc)
            else:
                self._set_progress(100.0)
                messagebox.showinfo("Succès", "Conversion terminée avec succès !")
                return

        self._remove_file(partial)
        if self.cancelled:
            self.log("\n[Conversion annulée par l'utilisateur]")
            self._set_progress(0.0)
        else:
            messagebox.showwarning(
                "Terminé",
                error or f"La conversion s'est arrêtée (code {returncode}).\n"
                         "Consultez le journal FFmpeg.")

    @staticmethod
    def _remove_file(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    def cancel_conversion(self) -> None:
        if self.process and self.process.poll() is None:
            self.cancelled = True
            self.process.terminate()

    def confirm_quit(self) -> bool:
        """Appelée par le menu avant fermeture : protège la conversion en cours."""
        if not self.converting:
            return True
        if not messagebox.askyesno(
                "Quitter", "Une conversion est en cours.\nL'interrompre et quitter ?"):
            return False
        # La conversion a pu se terminer pendant que la question était affichée
        if self.process:
            partial = self.process.args[-1]
            self.cancel_conversion()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            if self.cancelled:
                self._remove_file(partial)
        return True


def main() -> None:
    """Point d'entrée de l'application."""
    root = tk.Tk()
    WebMConverterApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
