#!/usr/bin/env python3
"""Fstabbi: manage SMB/NFS shares in /etc/fstab. Run as your normal user."""
import glob, json, os, re, shutil, socket, subprocess, sys, tempfile
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

FSTAB = "/etc/fstab"
CREDS = "/etc/fstabbi-creds"
TAG = "# fstabbi"          # marks the entries this app owns
PRISTINE_BAK = "/etc/fstab.pre-fstabbi"   # untouched /etc/fstab from before fstabbi first changed it
SNAPSHOT_GLOB = "/etc/fstab.snap.*.bak"
SNAPSHOT_BAK = "/etc/fstab.snap.{stamp}.bak"   # one snapshot per write, stamp filled in by backup_fstab
SNAPSHOT_KEEP = 3                          # newest timestamped snapshots to keep; older ones are deleted
VERSION = "development"     # replaced with the tag when packaged
TYPES = ("cifs", "nfs", "nfs4")
# resolved paths; Fedora Atomic links /mnt to /var/mnt and /media to /run/media
ALLOWED = ("/mnt/", "/media/", "/var/mnt/", "/run/media/")
# inside a Flatpak, system commands and files have to be reached on the host
FLATPAK = os.path.exists("/.flatpak-info")
HOST = ["flatpak-spawn", "--host"] if FLATPAK else []


def read(path):
    if FLATPAK:
        return subprocess.check_output(HOST + ["cat", path], text=True)
    with open(path) as f:
        return f.read()


def esc(s):
    return s.replace("\\", "\\134").replace(" ", "\\040").replace("\t", "\\011")


def unesc(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), s)


def shares():
    lines = read(FSTAB).splitlines()
    live = {unesc(p[1]) for p in map(str.split, read("/proc/mounts").splitlines())
            if p[2] in TYPES + ("smb3",)}
    out, managed = [], False
    for i, line in enumerate(lines):
        p = line.split()
        if len(p) >= 3 and not p[0].startswith("#") and p[2] in TYPES:
            target = unesc(p[1])
            out.append(dict(source=unesc(p[0]), target=target, type=p[2], line=i,
                            options=p[3] if len(p) > 3 else "defaults",
                            dump=int(p[4]) if len(p) > 4 else 0,
                            passno=int(p[5]) if len(p) > 5 else 0,
                            managed=managed, mounted=target in live))
        managed = line.strip() == TAG
    return out


# ---------- privileged helper (runs as root through pkexec) ----------

def run(*cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or f"{cmd[0]} failed")
    return r.stdout.strip()


AUTOMOUNT = "x-systemd.automount"


def arm(target, options):
    """Start the automount unit, if the share uses one. It must not be mounted."""
    if AUTOMOUNT in options:
        unit = run("systemd-escape", "-p", "--suffix=automount", target)
        subprocess.run(["systemctl", "start", unit], capture_output=True)


def mount_share(target, options):
    arm(target, options)
    if AUTOMOUNT in options:
        # starting the mount unit works while the automount is watching the folder
        unit = run("systemd-escape", "-p", "--suffix=mount", target)
        if subprocess.run(["systemctl", "start", unit], capture_output=True).returncode == 0:
            return
    run("mount", target)    # also gives a useful error message


NEEDS_SIGNIN = 3    # helper exit code: the window should ask for a username and password


def missing_signin(s):
    """The share's credentials file if it no longer exists, otherwise None."""
    for o in s["options"].split(","):
        if o.startswith("credentials="):
            path = unesc(o.partition("=")[2])
            return None if os.path.exists(path) else path


def signin(s, user, password):
    """Recreate a missing sign-in file, then mount the share."""
    path = missing_signin(s)
    if not path or os.path.dirname(path) != CREDS:    # only ever write our own files
        raise ValueError("Click Edit and enter the username and password there.")
    if not user or any(c in user + password for c in "\r\n\0"):
        raise ValueError("Enter a username and a password without line breaks.")
    options = s["options"].split(",")
    target = s["target"]
    if AUTOMOUNT in options:    # stop it so a wrong password gives a clear error
        for suffix in ("automount", "mount"):
            unit = run("systemd-escape", "-p", f"--suffix={suffix}", target)
            subprocess.run(["systemctl", "stop", unit], capture_output=True)
            subprocess.run(["systemctl", "reset-failed", unit], capture_output=True)
    os.makedirs(CREDS, mode=0o700, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(f"username={user}\npassword={password}\n")
    try:
        run("mount", target)
    except Exception:
        os.remove(path)    # so the next attempt asks again
        arm(target, options)
        raise
    if AUTOMOUNT in options:
        run("umount", target)
        mount_share(target, options)


def backup_fstab():
    """Back up /etc/fstab before fstabbi rewrites it.

    First call: copy fstab to PRISTINE_BAK, the untouched original. Later
    calls: write a timestamped snapshot. Old snapshots are deleted by
    rotate_snapshots() once the change has succeeded.
    """
    if not os.path.exists(PRISTINE_BAK):
        shutil.copy2(FSTAB, PRISTINE_BAK)
        return   # the pristine copy already records this pre-write state
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    snap = SNAPSHOT_BAK.format(stamp=stamp)
    shutil.copy2(FSTAB, snap)
    return snap   # path of this write's snapshot; rollbacks delete it


def rotate_snapshots():
    """Delete all but the newest SNAPSHOT_KEEP snapshots; call after success."""
    for old in sorted(glob.glob(SNAPSHOT_GLOB))[:-SNAPSHOT_KEEP]:
        os.remove(old)


def write_fstab(lines, backup=True):
    """Rewrite /etc/fstab; returns the snapshot path taken, or None."""
    snap = backup_fstab() if backup else None
    fd, tmp = tempfile.mkstemp(dir="/etc", prefix="fstab.")
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, FSTAB)
    subprocess.run(["systemctl", "daemon-reload"], check=False)
    return snap


def list_backups():
    """Snapshots from newest to oldest, then the copy made before the first change."""
    first = [PRISTINE_BAK] if os.path.exists(PRISTINE_BAK) else []
    return sorted(glob.glob(SNAPSHOT_GLOB), reverse=True) + first


def restore(path):
    """Replace fstab with a backup. The current fstab is backed up first."""
    content = read(path).splitlines()
    if content == read(FSTAB).splitlines():
        return
    before = shares()
    write_fstab(content)
    rotate_snapshots()
    after = shares()
    kept = {s["target"] for s in after}
    for s in before:    # stop watching folders that are no longer in fstab
        if s["target"] not in kept and not s["mounted"] and AUTOMOUNT in s["options"].split(","):
            unit = run("systemd-escape", "-p", "--suffix=automount", s["target"])
            subprocess.run(["systemctl", "stop", unit], capture_output=True)
    for s in after:
        if not s["mounted"]:
            arm(s["target"], s["options"].split(","))


def cred_path(target):
    return f"{CREDS}/{target.strip('/').replace('/', '_')}.cred"


# sign-in options: kept by the helper, hidden in the editor
SECRET = ("credentials=", "username=", "user=", "password=", "pass=")


def secret_option(o):
    return o == "guest" or o.startswith(SECRET)


def clean(d):
    opts = [o for o in d["options"].strip().split(",") if o]
    for o in opts:
        if not re.fullmatch(r"[A-Za-z0-9_.\-]+(=[A-Za-z0-9_.:+@/\\\-\"]*)?", o):
            raise ValueError(f"Invalid option: {o}")
        if secret_option(o):
            raise ValueError("Enter sign-in details in the username and password fields.")
    dump, passno = int(d["dump"]), int(d["passno"])
    if dump not in (0, 1) or passno not in (0, 1, 2):
        raise ValueError("Dump must be 0 or 1, and pass 0 to 2.")
    return opts or ["defaults"], dump, passno


def edit(d, s):
    """Rewrite an entry in place, restoring the old one if the new one fails."""
    kind, source, target = d["type"], d["source"].strip(), d["target"].strip()
    user, password = d.get("user", ""), d.get("password", "")
    if any(c in v for v in (source, target, user, password) for c in "\r\n\0"):
        raise ValueError("Fields cannot contain line breaks.")
    if source != s["source"]:
        pattern = r"//[^/]+/.+" if kind == "cifs" else r"[^/\s]+:/.*"
        if not re.fullmatch(pattern, source):
            raise ValueError("Use //server/share for SMB or server:/path for NFS.")
    if kind not in TYPES:
        raise ValueError("Unsupported type.")
    opts, dump, passno = clean(d)
    with open(FSTAB) as f:
        old = f.read().splitlines()
    if target != s["target"]:       # only a new folder has to meet these rules
        target = os.path.realpath(target)
        if not target.startswith(ALLOWED):
            raise ValueError("A new folder must be inside /mnt or /media.")
        if any(x["target"] == target for x in shares()):
            raise ValueError("That folder is already used in fstab.")
        if os.path.exists(target) and (not os.path.isdir(target) or os.listdir(target)):
            raise ValueError("Choose a new or empty folder.")

    kept = [o for o in s["options"].split(",") if secret_option(o)]
    own = cred_path(s["target"])
    new_cred, previous = None, {}
    if kind != "cifs":
        kept = []
    elif d.get("guest"):
        kept = ["guest"]
    else:
        info = dict(o.partition("=")[::2] for o in kept)
        path = unesc(info.get("credentials", ""))
        if path and os.path.exists(path):
            with open(path) as f:
                info.update((k.strip(), v.strip()) for k, v in
                            (x.split("=", 1) for x in f.read().splitlines() if "=" in x))
        # write a new file for new details, or to move one this app created
        if user or password or (path == own and target != s["target"]):
            new_cred = cred_path(target)
            text = (f"username={user or info.get('username') or info.get('user', '')}\n"
                    f"password={password or info.get('password') or info.get('pass', '')}\n")
            if info.get("domain"):
                text += f"domain={info['domain']}\n"
            kept = [f"credentials={esc(new_cred)}"]

    line = f"{esc(source)} {esc(target)} {kind} {','.join(opts + kept)} {dump} {passno}"
    mounted = s["mounted"]   # check before stopping automount, which can unmount the share
    unit = run("systemd-escape", "-p", "--suffix=automount", s["target"])
    subprocess.run(["systemctl", "stop", unit], capture_output=True)
    if any(x["target"] == s["target"] and x["mounted"] for x in shares()):
        run("umount", s["target"])

    def save(path, content):
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(content)

    snap = None   # set by write_fstab; the rollback below deletes it
    try:
        if new_cred:
            os.makedirs(CREDS, mode=0o700, exist_ok=True)
            if os.path.exists(new_cred):
                with open(new_cred) as f:
                    previous[new_cred] = f.read()
            save(new_cred, text)
        os.makedirs(target, exist_ok=True)
        snap = write_fstab(old[: s["line"]] + [line] + old[s["line"] + 1 :])
        run("mount", target)
        if not mounted or AUTOMOUNT in opts:
            run("umount", target)    # an automount cannot start over a mounted share
    except Exception:
        write_fstab(old, backup=False)
        if snap and os.path.exists(snap):
            os.remove(snap)   # failed edit leaves no snapshot behind
        if new_cred:
            if new_cred in previous:
                save(new_cred, previous[new_cred])
            elif os.path.exists(new_cred):
                os.remove(new_cred)
        if mounted:
            mount_share(s["target"], s["options"].split(","))
        else:
            arm(s["target"], s["options"].split(","))
        raise
    rotate_snapshots()
    # drop this app's old credentials file once nothing refers to it
    if os.path.exists(own) and f"credentials={esc(own)}" not in "\n".join(old[: s["line"]] + [line] + old[s["line"] + 1 :]):
        os.remove(own)
    if AUTOMOUNT in opts:
        if mounted:
            mount_share(target, opts)
        else:
            arm(target, opts)


def add(d):
    kind, source, target = d["type"], d["source"].strip(), d["target"].strip()
    user, password = d.get("user", ""), d.get("password", "")
    if any(c in v for v in (source, target, user, password) for c in "\r\n\0"):
        raise ValueError("Fields cannot contain line breaks.")
    pattern = r"//[^/]+/.+" if kind == "cifs" else r"[^/\s]+:/.*"
    if kind not in ("cifs", "nfs") or not re.fullmatch(pattern, source):
        raise ValueError("Use //server/share for SMB or server:/path for NFS.")
    target = os.path.realpath(target)
    if not target.startswith(ALLOWED):
        raise ValueError("The folder must be inside /mnt or /media.")
    with open(FSTAB) as f:
        lines = f.read().splitlines()
    if any(len(p) > 1 and not p[0].startswith("#") and unesc(p[1]) == target
           for p in map(str.split, lines)):
        raise ValueError("That folder is already used in fstab.")
    if os.path.exists(target) and (not os.path.isdir(target) or os.listdir(target)):
        raise ValueError("Choose a new or empty folder.")

    opts, dump, passno = clean(d)
    cred = None
    if kind == "cifs":
        if user:
            os.makedirs(CREDS, mode=0o700, exist_ok=True)
            cred = cred_path(target)
            with open(os.open(cred, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                f.write(f"username={user}\npassword={password}\n")
            opts.append(f"credentials={esc(cred)}")
        else:
            opts.append("guest")

    os.makedirs(target, exist_ok=True)
    entry = f"{esc(source)} {esc(target)} {kind} {','.join(opts)} {dump} {passno}"
    snap = write_fstab(lines + [TAG, entry])
    try:
        run("mount", target)
    except Exception:
        write_fstab(lines, backup=False)   # roll back a share that does not work
        if snap and os.path.exists(snap):
            os.remove(snap)   # failed add leaves no snapshot behind
        if cred:
            os.remove(cred)
        raise
    rotate_snapshots()
    if AUTOMOUNT in opts:
        run("umount", target)
        mount_share(target, opts)


def helper():
    try:
        d = json.load(sys.stdin)
        if d["action"] == "add":
            add(d)
        elif d["action"] == "reload":
            run("systemctl", "daemon-reload")
        elif d["action"] in ("restore", "delete_backup"):
            if d["path"] not in list_backups():     # never touch any other file as root
                raise ValueError("That backup no longer exists.")
            if d["action"] == "restore":
                restore(d["path"])
            else:
                os.remove(d["path"])
        else:
            s = next((s for s in shares() if s["target"] == d.get("original", d["target"])), None)
            if not s:
                raise ValueError("That share is no longer in fstab.")
            if d["action"] == "edit":
                edit(d, s)
            elif d["action"] == "signin":
                signin(s, d["user"], d["password"])
            elif d["action"] == "mount":
                if missing_signin(s):
                    sys.exit(NEEDS_SIGNIN)
                mount_share(s["target"], s["options"].split(","))
            elif d["action"] == "unmount":
                run("umount", s["target"])
            elif d["action"] == "remove" and s["managed"]:
                unit = run("systemd-escape", "-p", "--suffix=automount", s["target"])
                subprocess.run(["systemctl", "stop", unit], capture_output=True)
                if any(x["target"] == s["target"] and x["mounted"] for x in shares()):
                    run("umount", s["target"])
                with open(FSTAB) as f:
                    lines = f.read().splitlines()
                del lines[s["line"] - 1 : s["line"] + 1]
                write_fstab(lines)
                rotate_snapshots()
                if os.path.exists(cred_path(s["target"])):
                    os.remove(cred_path(s["target"]))
            else:
                raise ValueError("Action not allowed.")
    except Exception as e:
        sys.exit(str(e))


# ---------- network search (runs as the normal user) ----------

def output(cmd, stdin=""):
    try:
        return subprocess.run(HOST + cmd, input=stdin, capture_output=True, text=True,
                              timeout=12).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def port_open(host, port):
    try:
        with socket.create_connection((host, port), 0.4):
            return True
    except OSError:
        return False


def find_hosts():
    hosts = set()
    for service in ("_smb._tcp", "_nfs._tcp"):
        for line in output(["avahi-browse", "-rtp", service]).splitlines():
            p = line.split(";")
            if len(p) > 7 and p[0] == "=" and p[2] == "IPv4":
                hosts.add(p[7])
    try:    # also check the local /24 for servers that do not announce themselves
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.connect(("192.0.2.1", 9))     # picks the interface, sends nothing
            me = u.getsockname()[0]
        ips = [f"{me.rsplit('.', 1)[0]}.{n}" for n in range(1, 255)]
        with ThreadPoolExecutor(64) as pool:
            found = pool.map(lambda h: port_open(h, 445) or port_open(h, 2049), ips)
            hosts.update(h for h, ok in zip(ips, found) if ok and h != me)
    except OSError:
        pass
    return hosts


def search(host, user, password):
    results = []
    for h in [host] if host else sorted(find_hosts()):
        # sign-in details go through stdin so they never show in the process list
        args = ["smbclient", "-g", "-L", h] + (["-A", "/dev/stdin"] if user else ["-N"])
        auth = f"username = {user}\npassword = {password}\n" if user else ""
        found = []
        for line in output(args, auth).splitlines():
            p = line.split("|")
            if p[0] == "Disk" and not p[1].endswith("$"):
                found.append(("cifs", f"//{h}/{p[1]}"))
        for line in output(["showmount", "-e", "--no-headers", h]).splitlines():
            found.append(("nfs", f"{h}:{line.rsplit(None, 1)[0]}"))
        results += found or [(None, h)]      # still selectable, to add by hand
    return results


# ---------- interface ----------

def gui():
    # Use whichever binding is installed, PyQt6 preferred (smaller on Fedora)
    try:
        from PyQt6.QtCore import Qt, QProcess, QTimer, QUrl
        from PyQt6.QtGui import QDesktopServices, QIcon
        from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout,
            QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
            QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget)
        # PyQt6 enums are scoped, PySide6 ones are not
        PlainText = Qt.TextFormat.PlainText
        NoFrame = QFrame.Shape.NoFrame
        Yes = QMessageBox.StandardButton.Yes
        Password = QLineEdit.EchoMode.Password
        UserRole = Qt.ItemDataRole.UserRole
    except ImportError:
        from PySide6.QtCore import Qt, QProcess, QTimer, QUrl
        from PySide6.QtGui import QDesktopServices, QIcon
        from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout,
            QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
            QMenu, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget)
        PlainText, NoFrame = Qt.PlainText, QFrame.NoFrame
        Yes, Password = QMessageBox.Yes, QLineEdit.Password
        UserRole = Qt.UserRole

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    dark = app.palette().window().color().lightness() < 128
    bg, view, fg, muted, border = (
        ("#2a2e32", "#1b1e20", "#fcfcfc", "#a1a9b1", "#4d5257") if dark else
        ("#eff0f1", "#fcfcfc", "#232629", "#707d8a", "#bcc0c4"))
    button_bg = "#31363b" if dark else "#fcfcfc"
    # Plasma's Breeze icons, when installed
    if QIcon.themeName() in ("", "hicolor"):
        QIcon.setThemeName("breeze-dark" if dark else "breeze")
    QIcon.setFallbackThemeName("breeze")
    app.setStyleSheet(f"""
        QWidget {{ background:{bg}; color:{fg}; font-family:"Noto Sans"; font-size:13px; }}
        QFrame#toolbar {{ border-bottom:1px solid {border}; }}
        QScrollArea, QWidget#list, QListWidget {{ background:{view}; }}
        QFrame#row, QFrame#row QLabel {{ background:{view}; }}
        QFrame#row {{ border:0; border-bottom:1px solid {border}; }}
        QFrame#row QLabel {{ border:0; }}
        QLabel#title {{ font-size:18px; }}
        QLabel#name {{ font-size:14px; font-weight:600; }}
        QLabel#muted {{ color:{muted}; }}
        QPushButton {{ background:{button_bg}; border:1px solid {border}; border-radius:5px; padding:6px 12px; }}
        QPushButton:hover, QPushButton:focus {{ border-color:#3daee9; }}
        QPushButton:pressed, QPushButton#primary {{ background:rgba(61,174,233,70); border-color:#3daee9; }}
        QPushButton:disabled {{ color:{muted}; }}
        QFrame#toolbar QPushButton {{ background:transparent; border-color:transparent; }}
        QFrame#toolbar QPushButton:hover {{ border-color:#3daee9; }}
        QLineEdit, QComboBox {{ background:{view}; border:1px solid {border}; border-radius:5px; padding:5px; }}
        QLineEdit:focus, QComboBox:focus {{ border-color:#3daee9; }}
        QMenu {{ background:{view}; border:1px solid {border}; padding:4px; }}
        QMenu::item {{ padding:6px 24px; }}
        QMenu::item:selected {{ background:#3daee9; color:white; }}
        QPlainTextEdit {{ background:{view}; border:1px solid {border}; border-radius:5px; font-family:monospace; }}
        QListWidget {{ border:1px solid {border}; border-radius:5px; }}
        QListWidget::item {{ padding:6px; }}
        QListWidget::item:selected {{ background:#3daee9; color:white; }}
        QTabWidget::pane {{ border:1px solid {border}; }}
        QTabBar::tab {{ padding:6px 14px; border-bottom:2px solid transparent; }}
        QTabBar::tab:selected {{ border-bottom-color:#3daee9; }}
    """)

    def label(text, name="muted"):
        w = QLabel(text)
        w.setObjectName(name)
        w.setTextFormat(PlainText)
        return w

    def button(text, slot, primary=False, icon=None):
        b = QPushButton(text)
        if icon:
            b.setIcon(QIcon.fromTheme(icon))
        if primary:
            b.setObjectName("primary")
        b.clicked.connect(lambda _=False: slot())
        return b

    win = QWidget()
    win.setWindowTitle("Network Shares — Fstabbi")
    win.resize(860, 540)
    root = QVBoxLayout(win)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    toolbar = QFrame()
    toolbar.setObjectName("toolbar")
    head = QHBoxLayout(toolbar)
    head.setContentsMargins(12, 6, 8, 6)
    root.addWidget(toolbar)
    head.addWidget(label("Network shares", "title"))
    head.addStretch()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(NoFrame)
    status = label("")
    status.setWordWrap(True)

    def call(data, parent, done=lambda: None):
        """Run the helper as root without freezing the window."""
        p = QProcess(win)
        parent.setEnabled(False)
        status.setText("Working…")

        def finished(code, *_):
            parent.setEnabled(True)
            err = bytes(p.readAllStandardError()).decode(errors="replace").strip()
            status.setText("")
            if code == 0:
                done()
            elif code == NEEDS_SIGNIN:
                signin_dialog(data["target"])
            elif code != 126:   # 126 means the password prompt was dismissed
                QMessageBox.warning(parent, "Could not complete", err or "Authorization failed.")
            refresh()

        p.finished.connect(finished)
        # the host cannot see files inside the sandbox, so pass it the source code
        code = ["-c", open(__file__).read()] if FLATPAK else [os.path.abspath(__file__)]
        cmd = HOST + ["pkexec", "/usr/bin/python3", "-I", *code, "--helper"]
        p.start(cmd[0], cmd[1:])
        p.write(json.dumps(data).encode())
        p.closeWriteChannel()

    def signin_dialog(target):
        dlg = QDialog(win)
        dlg.setWindowTitle("Sign in")
        form = QFormLayout(dlg)
        form.addRow(label(f"The saved sign-in for {target} is gone. Enter it again."))
        user, password = QLineEdit(), QLineEdit()
        password.setEchoMode(Password)
        form.addRow("Username", user)
        form.addRow("Password", password)
        form.addRow(button("Mount", lambda: call(
            {"action": "signin", "target": target, "user": user.text(),
             "password": password.text()}, dlg, dlg.accept), True))
        dlg.exec()

    def remove(target):
        if QMessageBox.question(win, "Remove share",
                f"Unmount {target} and remove it from fstab?") == Yes:
            call({"action": "remove", "target": target}, win)

    def browse(target):
        opened = (subprocess.run(HOST + ["xdg-open", target]).returncode == 0 if FLATPAK
                  else QDesktopServices.openUrl(QUrl.fromLocalFile(target)))
        if not opened:
            QMessageBox.warning(win, "Could not open folder", f"Open {target} in your file manager.")

    def reload_daemon():
        call({"action": "reload"}, win,
             lambda: QMessageBox.information(win, "Daemon reloaded", "systemd has reread its configuration."))

    def about():
        QMessageBox.about(win, "About Fstabbi",
                          f"<h3>Fstabbi</h3><p>Version {VERSION}</p>"
                          "<p>Manage SMB and NFS shares in fstab.</p>"
                          "<p><a href='https://github.com/Adde2000/Fstabbi'>Project on GitHub</a></p>")

    def backup_name(path):
        if path == PRISTINE_BAK:
            return "Before the first change"
        found = re.search(r"snap\.(\d{8}-\d{6})", path)
        if not found:
            return os.path.basename(path)
        return datetime.strptime(found[1], "%Y%m%d-%H%M%S").strftime("%Y-%m-%d  %H:%M:%S")

    def backups_dialog():
        dlg = QDialog(win)
        dlg.setWindowTitle("Fstab backups")
        room = win.screen().availableGeometry()
        dlg.resize(min(820, room.width() - 40), min(460, room.height() - 120))
        col = QVBoxLayout(dlg)
        col.addWidget(label("Each backup is a copy of /etc/fstab from before a change."))
        row = QHBoxLayout()
        col.addLayout(row, 1)
        items = QListWidget()
        items.setFixedWidth(220)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        row.addWidget(items)
        row.addWidget(view, 1)

        def selected():
            item = items.currentItem()
            return item.data(UserRole) if item else None

        def show():
            path = selected()
            restore_button.setEnabled(bool(path))
            delete_button.setEnabled(bool(path))
            if not path:
                view.setPlainText("No backups yet.")
                return
            try:
                view.setPlainText(read(path))
            except (OSError, subprocess.CalledProcessError) as e:
                view.setPlainText(f"Could not read this backup: {e}")

        def reload():
            items.clear()
            for path in list_backups():
                item = QListWidgetItem(backup_name(path))
                item.setData(UserRole, path)
                item.setToolTip(path)
                items.addItem(item)
            items.setCurrentRow(0)
            show()

        def restore_selected():
            path = selected()
            if read(path).splitlines() == read(FSTAB).splitlines():
                QMessageBox.information(dlg, "Nothing to restore",
                                        "This backup is the same as the current fstab.")
                return
            if QMessageBox.question(dlg, "Restore backup",
                    f"Replace the whole of /etc/fstab with “{backup_name(path)}”?\n\n"
                    "This also undoes later changes made outside Fstabbi. Mounted shares "
                    "stay mounted. SMB shares removed since then will ask you to sign in again.") == Yes:
                call({"action": "restore", "path": path}, dlg, reload)

        def delete_selected():
            path = selected()
            warning = ("\n\nThis is your oldest copy of fstab. It cannot be recreated."
                       if path == PRISTINE_BAK else "")
            if QMessageBox.question(dlg, "Delete backup",
                    f"Permanently delete “{backup_name(path)}”?{warning}") == Yes:
                call({"action": "delete_backup", "path": path}, dlg, reload)

        buttons = QHBoxLayout()
        col.addLayout(buttons)
        restore_button = button("Restore", restore_selected, icon="edit-undo")
        delete_button = button("Delete", delete_selected, icon="edit-delete")
        buttons.addWidget(restore_button)
        buttons.addWidget(delete_button)
        buttons.addStretch()
        buttons.addWidget(button("Close", dlg.accept))
        items.currentItemChanged.connect(lambda *_: show())
        reload()
        dlg.exec()

    def refresh():
        body = QWidget()
        col = QVBoxLayout(body)
        body.setObjectName("list")
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        items = shares()
        if not items:
            col.addWidget(label("No shares yet. Choose “Add share” to connect one."))
        for s in items:
            box = QFrame()
            box.setObjectName("row")
            row = QHBoxLayout(box)
            row.setContentsMargins(12, 10, 10, 10)
            picture = QLabel()
            picture.setPixmap(QIcon.fromTheme("folder-remote").pixmap(32, 32))
            row.addWidget(picture)
            dot = QLabel("●")
            dot.setStyleSheet(f"color:{'#22a06b' if s['mounted'] else muted};")
            row.addWidget(dot)
            text = QVBoxLayout()
            text.addWidget(label(s["source"], "name"))
            state = "Mounted" if s["mounted"] else "Not mounted"
            text.addWidget(label(f"{state} at {s['target']}"))
            if not s["managed"]:
                note = label("Added manually. To delete it, remove its line from /etc/fstab.")
                note.setWordWrap(True)
                text.addWidget(note)
            row.addLayout(text, 1)
            if s["mounted"]:
                row.addWidget(button("Browse", lambda t=s["target"]: browse(t), icon="folder-open"))
            action = "unmount" if s["mounted"] else "mount"
            row.addWidget(button(action.title(), lambda a=action, t=s["target"]:
                                 call({"action": a, "target": t}, win),
                                 icon="media-eject" if s["mounted"] else "media-mount"))
            row.addWidget(button("Edit", lambda e=s: share_dialog(e), icon="document-edit"))
            if s["managed"]:
                row.addWidget(button("Remove", lambda t=s["target"]: remove(t), icon="edit-delete"))
            col.addWidget(box)
        col.addStretch()
        scroll.setWidget(body)

    def share_dialog(entry=None, found=None):
        """Add a share, or edit the options of an existing entry."""
        dlg = QDialog(win)
        dlg.setWindowTitle("Edit share" if entry else "Add share")
        basic = QWidget()
        form = QFormLayout(basic)
        kind = QComboBox()
        kind.addItem("Windows / Samba (SMB)", "cifs")
        kind.addItem("NFS", "nfs")
        source, target, user, password, options = (QLineEdit() for _ in range(5))
        target.setPlaceholderText("/mnt/media")
        user.setPlaceholderText("Leave empty for guest access")
        password.setEchoMode(Password)
        for name, w in (("Type", kind), ("Share", source), ("Folder", target),
                        ("Username", user), ("Password", password)):
            form.addRow(name, w)
            if w is target:
                form.addRow("", label("Must be inside /mnt or /media, for example /mnt/media."))
        guest = QCheckBox("Switch to guest access")
        form.addRow("", guest)

        more = QWidget()
        grid = QGridLayout(more)
        grid.setContentsMargins(10, 10, 10, 10)
        checks, fields = {}, {}

        def parts():
            return [o for o in options.text().split(",") if o]

        def put(key, value):
            """Replace one option in the options line. None removes it."""
            kept = [o for o in parts() if o.split("=")[0] != key]
            if value is not None:
                kept.append(f"{key}={value}" if value else key)
            options.setText(",".join(kept))

        def sync():
            now = dict(o.partition("=")[::2] for o in parts())
            for key, w in checks.items():
                w.setChecked(key in now)
            for key, w in fields.items():
                w.setText(now.get(key, ""))

        for i, (key, text) in enumerate((
                ("ro", "Read only"), ("noauto", "Do not mount at boot"),
                ("x-systemd.automount", "Mount when first opened"),
                ("nofail", "Boot even if unavailable"), ("_netdev", "Wait for network"),
                ("soft", "Give up if server stops replying"),
                ("nosuid", "Block setuid programs"), ("nodev", "Block device files"))):
            checks[key] = w = QCheckBox(text)
            w.clicked.connect(lambda on, k=key: put(k, "" if on else None))
            grid.addWidget(w, i // 2, i % 2)
        for i, (key, text) in enumerate((
                ("vers", "Protocol version"), ("uid", "Owner ID (SMB)"), ("gid", "Group ID (SMB)"),
                ("file_mode", "File mode (SMB)"), ("dir_mode", "Folder mode (SMB)"),
                ("x-systemd.idle-timeout", "Idle unmount (seconds)"),
                ("x-systemd.mount-timeout", "Mount timeout (seconds)"))):
            fields[key] = w = QLineEdit()
            w.setPlaceholderText("Default")
            w.textEdited.connect(lambda value, k=key: put(k, value or None))
            grid.addWidget(label(text), 4 + i, 0)
            grid.addWidget(w, 4 + i, 1)

        dump, passno = QComboBox(), QComboBox()
        dump.addItems(["0", "1"])
        passno.addItems(["0", "1", "2"])
        grid.addWidget(label("All options (edit freely)"), 11, 0)
        grid.addWidget(options, 11, 1)
        for row, (text, w) in enumerate((("Dump", dump), ("fsck pass", passno)), 12):
            grid.addWidget(label(text), row, 0)
            grid.addWidget(w, row, 1)
        options.textChanged.connect(lambda _: sync())

        def switch():
            smb = kind.currentData() == "cifs"
            user.setEnabled(smb and not guest.isChecked())
            password.setEnabled(smb and not guest.isChecked())
            guest.setVisible(bool(entry) and smb)
            source.setPlaceholderText("//192.168.1.10/media" if smb else "192.168.1.10:/srv/media")
            if not entry:
                # keep a half-typed address in step with the chosen type
                bare = re.fullmatch(r"//([^/]+)/?|([^/]+):/?", source.text())
                if bare:
                    server = bare[1] or bare[2]
                    source.setText(f"//{server}/" if smb else f"{server}:/")
                base = "_netdev,nofail,nosuid,nodev,x-systemd.automount"
                options.setText(base + (f",uid={os.getuid()},gid={os.getgid()},iocharset=utf8"
                                        if smb else ""))

        def change_type():
            switch()
            if entry:   # drop or add the options that only apply to one type
                for key in ("vers", "uid", "gid", "file_mode", "dir_mode", "iocharset"):
                    put(key, None)
                if kind.currentData() == "cifs":
                    put("uid", str(os.getuid()))
                    put("gid", str(os.getgid()))
                    put("iocharset", "utf8")

        kind.currentIndexChanged.connect(change_type)
        guest.toggled.connect(lambda _: switch())
        if found:
            kind.setCurrentIndex(kind.findData(found[0]))
            source.setText(found[1])
            name = re.sub(r"[^A-Za-z0-9_-]+", "-", found[1].rstrip("/").split("/")[-1])
            if not re.fullmatch(r"//[^/]+/|[^/]+:/", found[1]):
                target.setText(f"/mnt/{name or 'share'}")
            user.setText(found[2])
            password.setText(found[3])
        if entry:
            kind.blockSignals(True)
            if entry["type"] == "nfs4":
                kind.setItemData(1, "nfs4")
            kind.setCurrentIndex(0 if entry["type"] == "cifs" else 1)
            kind.blockSignals(False)
            source.setText(entry["source"])
            target.setText(entry["target"])
            user.setPlaceholderText("Leave empty to keep the current sign-in")
            password.setPlaceholderText("Leave empty to keep the current password")
        switch()
        if entry:
            options.setText(",".join(o for o in entry["options"].split(",")
                                     if not secret_option(o)))
            dump.setCurrentText(str(entry["dump"]))
            passno.setCurrentText(str(entry["passno"]))
        # The dialog keeps one size; each tab scrolls if it does not fit
        outer = QVBoxLayout(dlg)
        tabs = QTabWidget()
        for title, page in (("Basic", basic), ("Advanced options", more)):
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(NoFrame)
            area.setWidget(page)
            tabs.addTab(area, title)
        outer.addWidget(tabs)
        room = win.screen().availableGeometry()
        dlg.resize(min(600, room.width() - 40), min(480, room.height() - 120))

        def state():
            # sorted, so unticking and re-ticking a box doesn't count as a change
            return (kind.currentData(), source.text().strip(), target.text().strip(),
                    user.text(), password.text(), guest.isChecked(),
                    sorted(o for o in options.text().strip().split(",") if o),
                    dump.currentText(), passno.currentText())

        initial = state()

        def save_share():
            if entry and state() == initial:
                dlg.accept()    # nothing changed, so leave the system alone
                return
            data = dict(
                action="edit" if entry else "add", type=kind.currentData(),
                source=source.text(), target=target.text(), user=user.text(),
                password=password.text(), guest=guest.isChecked(),
                options=options.text(), dump=dump.currentText(),
                passno=passno.currentText())
            if entry:
                data["original"] = entry["target"]
            call(data, dlg, dlg.accept)

        outer.addWidget(button("Save changes" if entry else "Add and mount", save_share, True))
        dlg.exec()

    def search_dialog():
        dlg = QDialog(win)
        dlg.setWindowTitle("Search network")
        dlg.resize(520, 420)
        form = QFormLayout(dlg)
        host, user, password = QLineEdit(), QLineEdit(), QLineEdit()
        host.setPlaceholderText("Leave empty to search the local network")
        user.setPlaceholderText("Optional, for protected SMB shares")
        password.setEchoMode(Password)
        results = QListWidget()
        for name, w in (("Server", host), ("Username", user), ("Password", password)):
            form.addRow(name, w)
        pool = ThreadPoolExecutor(1)
        timer = QTimer(dlg)
        job = []

        def start():
            results.clear()
            results.addItem("Searching…")
            go.setEnabled(False)
            job[:] = [pool.submit(search, host.text().strip(), user.text(), password.text())]
            timer.start(200)

        def poll():
            if not job[0].done():
                return
            timer.stop()
            go.setEnabled(True)
            results.clear()
            for kind, text in job[0].result():
                item = QListWidgetItem(text if kind else
                                       f"{text}: no shares listed (select to enter one)")
                item.setData(UserRole, (kind, text))
                results.addItem(item)
            if not results.count():
                results.addItem("No servers found. Enter a server name or address above.")

        def use():
            item = results.currentItem()
            data = item.data(UserRole) if item else None
            if not data and host.text().strip():
                data = (None, host.text().strip())      # use the typed address
            if not data:
                status.setText("Select a result or enter a server address.")
                QMessageBox.information(dlg, "No server chosen", status.text())
                status.setText("")
                return
            kind, source = data
            if not kind:    # only a server address: guess the type, leave the share to type
                server = source
                nfs = port_open(server, 2049) and not port_open(server, 445)
                kind, source = ("nfs", f"{server}:/") if nfs else ("cifs", f"//{server}/")
            dlg.accept()
            share_dialog(found=(kind, source, user.text(), password.text()))

        timer.timeout.connect(poll)
        go = button("Search", start, True)
        form.addRow(go)
        form.addRow(results)
        form.addRow(button("Add selected share or server", use))
        results.itemDoubleClicked.connect(lambda _: use())
        dlg.exec()
        pool.shutdown(wait=False)

    head.addWidget(button("Refresh", refresh, icon="view-refresh"))
    head.addWidget(button("Search network", search_dialog, icon="network-workgroup"))
    head.addWidget(button("Add share", share_dialog, icon="list-add"))
    tools = button("Tools", lambda: None, icon="configure")
    menu = QMenu(tools)
    for text, slot, icon in (("Reload daemon", reload_daemon, "system-reboot"),
                             ("Backups…", backups_dialog, "document-open-recent"),
                             ("About", about, "help-about")):
        action = menu.addAction(QIcon.fromTheme(icon), text)
        action.triggered.connect(lambda _=False, run_slot=slot: run_slot())
    tools.setMenu(menu)
    head.addWidget(tools)
    root.addWidget(scroll, 1)
    root.addWidget(status)
    refresh()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    helper() if "--helper" in sys.argv else gui()