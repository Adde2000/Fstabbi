Name:           fstabbi
Version:        %{ver}
Release:        1
Summary:        Manage SMB and NFS shares in fstab
License:        GPL-3.0-only
URL:            https://github.com/Adde2000/Fstabbi
BuildArch:      noarch

Requires:       python3 python3-pyqt6-base /usr/bin/pkexec systemd cifs-utils nfs-utils
Recommends:     samba-client avahi-tools breeze-icon-theme qt6-qtsvg xdg-utils

%description
A small Qt application to add, edit and mount network shares.

%install
install -Dm644 %{_sourcedir}/fstabbi.py %{buildroot}%{_datadir}/fstabbi/fstabbi.py
sed -i 's/^VERSION = .*/VERSION = "%{version}"/' %{buildroot}%{_datadir}/fstabbi/fstabbi.py
mkdir -p %{buildroot}%{_bindir} %{buildroot}%{_datadir}/applications
printf '#!/bin/sh\nexec /usr/bin/python3 %{_datadir}/fstabbi/fstabbi.py "$@"\n' > %{buildroot}%{_bindir}/fstabbi
chmod 755 %{buildroot}%{_bindir}/fstabbi
cat > %{buildroot}%{_datadir}/applications/fstabbi.desktop <<DESKTOP
[Desktop Entry]
Type=Application
Name=Fstabbi
Comment=Manage network shares in fstab
Exec=fstabbi
Icon=folder-remote
Categories=System;
DESKTOP

%files
%{_bindir}/fstabbi
%{_datadir}/fstabbi/
%{_datadir}/applications/fstabbi.desktop
