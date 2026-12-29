Name:           netmount
Version:        %{ver}
Release:        1
Summary:        Manage SMB and NFS shares in fstab
# Replace once the project has a license
License:        LicenseRef-Unspecified
URL:            https://github.com/Adde2000/Netmount
BuildArch:      noarch

Requires:       python3 python3-pyside6 /usr/bin/pkexec systemd cifs-utils nfs-utils
Recommends:     samba-client avahi-tools breeze-icon-theme qt6-qtsvg xdg-utils

%description
A small Qt application to add, edit and mount network shares.

%install
install -Dm644 %{_sourcedir}/netmount.py %{buildroot}%{_datadir}/netmount/netmount.py
sed -i 's/^VERSION = .*/VERSION = "%{version}"/' %{buildroot}%{_datadir}/netmount/netmount.py
mkdir -p %{buildroot}%{_bindir} %{buildroot}%{_datadir}/applications
printf '#!/bin/sh\nexec /usr/bin/python3 %{_datadir}/netmount/netmount.py "$@"\n' > %{buildroot}%{_bindir}/netmount
chmod 755 %{buildroot}%{_bindir}/netmount
cat > %{buildroot}%{_datadir}/applications/netmount.desktop <<DESKTOP
[Desktop Entry]
Type=Application
Name=NetMount
Comment=Manage network shares in fstab
Exec=netmount
Icon=folder-remote
Categories=System;
DESKTOP

%files
%{_bindir}/netmount
%{_datadir}/netmount/
%{_datadir}/applications/netmount.desktop
