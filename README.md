# NetMount

A small Qt app for managing SMB (Windows/Samba) and NFS network shares in `/etc/fstab` on Linux, styled after KDE Plasma's Breeze theme.

## Features

- Add, edit, mount, unmount and browse network shares
- Edit shares you added to `fstab` by hand
- Search the local network for servers and shares
- Set common mount options with checkboxes, or type any option yourself
- Reload the systemd daemon from the toolbar

## Install on Debian

The package is built for and install-tested on **Debian 13 (trixie)**.

### From the APT repository (recommended)

This way, you get updates with the rest of your system.

```bash
sudo apt update
sudo apt install curl ca-certificates
sudo mkdir -p /etc/apt/keyrings
sudo curl -fsSL https://adde2000.github.io/Netmount/netmount.asc -o /etc/apt/keyrings/netmount.asc
echo "deb [signed-by=/etc/apt/keyrings/netmount.asc] https://adde2000.github.io/Netmount ./" | sudo tee /etc/apt/sources.list.d/netmount.list
sudo apt update
sudo apt install netmount
```

To update later:

```bash
sudo apt update && sudo apt upgrade
```

### From a downloaded package

Download the `.deb` from the [releases page](https://github.com/Adde2000/Netmount/releases), then run this in the download folder:

```bash
sudo apt install ./netmount_*_all.deb
```

Packages installed this way only update automatically if you also add the APT repository.

## Install on Fedora

```bash
sudo curl -fsSL https://adde2000.github.io/Netmount/rpm/netmount.repo -o /etc/yum.repos.d/netmount.repo
sudo dnf install netmount
```

Accept the signing key when asked. Updates arrive with `sudo dnf upgrade`.

On Silverblue, Kinoite and other Atomic editions, run the same `curl` command, then `sudo rpm-ostree install netmount` and reboot.

You can also download the `.rpm` from the [releases page](https://github.com/Adde2000/Netmount/releases) and run `sudo dnf install ./netmount-*.noarch.rpm`.

The Fedora package depends on `python3-pyqt6-base`, which only pulls in the base Qt libraries; the Debian package uses the PySide6 sub-packages the app needs (`python3-pyside6.qtcore`, `.qtgui`, `.qtwidgets`). The app runs with whichever binding is installed, PyQt6 preferred when both are present.

## Usage

Start **NetMount** from your application menu, or run `netmount`. Run it as your normal user, not with `sudo`. It asks for your password when it needs to change the system.

- **Add share:** enter the share (`//server/share` or `server:/path`) and a folder inside `/mnt` or `/media`.
- **Search network:** find servers and shares. Only scan networks you are allowed to.
- **Advanced options:** set mount options, dump and fsck pass.

### Missing tools and search results

Network search uses these tools. **If one is missing, it is skipped without an error**, so you may see fewer servers or no shares.

| Tool | Used for | Debian package | Fedora package |
| --- | --- | --- | --- |
| `avahi-browse` | Finding servers that announce themselves | `avahi-utils` | `avahi-tools` |
| `smbclient` | Listing SMB shares | `smbclient` | `samba-client` |
| `showmount` | Listing NFS exports | `nfs-common` | `nfs-utils` |

To install them:

```bash
# Debian
sudo apt install avahi-utils smbclient nfs-common

# Fedora
sudo dnf install avahi-tools samba-client nfs-utils
```

A server with no listed shares can still be selected, and you can type the share name yourself.

## What it changes on your system

- Edits `/etc/fstab`, keeping a copy of the previous version in `/etc/fstab.netmount.bak`.
- Stores SMB sign-in details entered in the app in root-only files under `/etc/netmount-creds`.
- Marks shares it adds with a `# netmount` comment. Only these have a **Remove** button. Delete other entries from `/etc/fstab` by hand.

Passwords already written directly in `fstab` stay there, and in the backup, until replaced.

## Uninstall

```bash
# Debian
sudo apt remove netmount
sudo rm -f /etc/apt/sources.list.d/netmount.list /etc/apt/keyrings/netmount.asc

# Fedora
sudo dnf remove netmount
sudo rm -f /etc/yum.repos.d/netmount.repo
```

Your `fstab` entries and saved sign-in files are not removed, so your shares keep working. Remove unwanted shares in the app before uninstalling.

## Building the package

```bash
sh packaging/build-deb.sh 1.0.0
rpmbuild -bb packaging/netmount.spec --define "ver 1.0.0" --define "_sourcedir $PWD" --define "_rpmdir $PWD/dist"
```

The package is written to `dist/`. Pushing a tag such as `v1.0.0` runs the GitHub Actions workflow, which builds both packages, publishes the APT and DNF repositories and creates a release.

## License

GPLv3 — see [LICENSE](LICENSE).