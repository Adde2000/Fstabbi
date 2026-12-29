#!/bin/sh
# Usage: packaging/build-deb.sh VERSION
set -eu
VERSION=$1
ROOT=$(mktemp -d)
chmod 755 "$ROOT"
mkdir -p "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/usr/share/applications" dist
install -Dm644 fstabbi.py "$ROOT/usr/lib/fstabbi/fstabbi.py"
sed -i "s/^VERSION = .*/VERSION = \"$VERSION\"/" "$ROOT/usr/lib/fstabbi/fstabbi.py"

printf '#!/bin/sh\nexec /usr/bin/python3 /usr/lib/fstabbi/fstabbi.py "$@"\n' > "$ROOT/usr/bin/fstabbi"
chmod 755 "$ROOT/usr/bin/fstabbi"

cat > "$ROOT/usr/share/applications/fstabbi.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Fstabbi
Comment=Manage network shares in fstab
Exec=fstabbi
Icon=folder-remote
Categories=System;
DESKTOP

cat > "$ROOT/DEBIAN/control" <<CONTROL
Package: fstabbi
Version: $VERSION
Architecture: all
Maintainer: Fstabbi maintainers <noreply@example.com>
Depends: python3, python3-pyside6.qtcore, python3-pyside6.qtgui, python3-pyside6.qtwidgets, pkexec, systemd, cifs-utils, nfs-common
Recommends: smbclient, avahi-utils, breeze-icon-theme, qt6-svg-plugins, xdg-utils
Section: admin
Priority: optional
Description: Manage SMB and NFS shares in fstab
 A small Qt application to add, edit and mount network shares.
CONTROL

dpkg-deb --root-owner-group --build "$ROOT" "dist/fstabbi_${VERSION}_all.deb"
rm -rf "$ROOT"
