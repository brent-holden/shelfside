# Built by packaging/build-rpm.sh (which passes the version):
#   rpmbuild -bb --define "shelfside_version X.Y.Z" \
#            --define "shelfside_src DIR" shelfside.spec
%global app_id io.github.shelfside.Shelfside

Name:           shelfside
Version:        %{shelfside_version}
Release:        1%{?dist}
Summary:        Persistent drag-and-drop shelves for GNOME
License:        MIT
URL:            https://github.com/brent-holden/shelfside
BuildArch:      noarch

BuildRequires:  desktop-file-utils

Requires:       python3
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       glib2
Requires:       gdk-pixbuf2

%description
Shelfside is a compact GNOME utility for collecting files, folders, web
links, and text on named shelves.  Shelves are durable: unlike a temporary
clipboard, they survive restarts and can be created, renamed, colored,
pinned, and deleted.

Drag items back out to Files, an editor, a browser, or another shelf.  Drags
are copy-only and never move or delete the source.  Shelfside can export a
shelf as UTF-8 text, create a safe ZIP from selected local files, reveal
files through the file manager, and report missing references without
touching them.

A command-line interface supports add, list, export, and window toggle
operations through the running application, so scripts never create a
second store writer.  The optional GNOME Shell companion files are
installed under /usr/share/shelfside/gnome-extension but are never enabled
automatically.

%prep

%build

%install
%{shelfside_src}/packaging/stage.sh %{buildroot}
desktop-file-validate %{buildroot}%{_datadir}/applications/%{app_id}.desktop

%files
%license %{_datadir}/licenses/shelfside/LICENSE
%{_bindir}/shelfside
%{_datadir}/shelfside/
%{_datadir}/applications/%{app_id}.desktop
%{_datadir}/metainfo/%{app_id}.metainfo.xml
%{_datadir}/icons/hicolor/scalable/apps/%{app_id}.svg

%changelog
* %{shelfside_date} Brent Holden <brent.holden@gmail.com> - %{shelfside_version}-1
- Shelfside %{shelfside_version}; see
  https://github.com/brent-holden/shelfside/releases