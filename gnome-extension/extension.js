// Shelfside companion extension (GNOME 45+ ESM format).
//
// A normal Wayland client cannot make itself always-on-top.  This optional
// companion does that for *Shelfside* windows only, and provides a panel
// button that launches/toggles the app.  It is intentionally small and fully
// reversible: disable() destroys the button, disconnects every signal, forgets
// every window, and calls unmake_above() on windows it changed.

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import St from 'gi://St';
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';

const APP_ID = 'io.github.shelfside.Shelfside';
const APP_WMCLASS = 'Shelfside';
const APP_WMCLASS_LOWER = 'shelfside';

export default class ShelfsideExtension extends Extension {
    enable() {
        this._watched = new Map();
        this._above = new Set();
        this._displaySignal = 0;
        this._indicator = null;

        this._indicator = new PanelMenu.Button(0.0, 'Shelfside', false);
        this._indicator.add_child(new St.Icon({
            icon_name: APP_ID,
            style_class: 'system-status-icon',
        }));
        this._indicator.connect('clicked', () => this._toggle());
        Main.panel.addToStatusArea('shelfside', this._indicator, 0, 'right');

        this._displaySignal = global.display.connect(
            'window-created', (_display, win) => this._watchWindow(win));
        for (const actor of global.get_window_actors()) {
            const win = actor.get_meta_window();
            if (win)
                this._watchWindow(win);
        }
    }

    disable() {
        if (this._displaySignal) {
            global.display.disconnect(this._displaySignal);
            this._displaySignal = 0;
        }
        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
        if (this._watched) {
            for (const [win, ids] of this._watched) {
                for (const id of ids) {
                    try {
                        win.disconnect(id);
                    } catch (_e) {
                        // Window may already be gone.
                    }
                }
            }
            this._watched.clear();
            this._watched = null;
        }
        if (this._above) {
            for (const win of this._above) {
                try {
                    win.unmake_above();
                } catch (_e) {
                    // Window may already be gone.
                }
            }
            this._above.clear();
            this._above = null;
        }
    }

    _isShelfside(win) {
        // Preferred identity: the GTK application id exported by the window.
        try {
            if (typeof win.get_gtk_application_id === 'function' &&
                win.get_gtk_application_id() === APP_ID)
                return true;
        } catch (_e) {
            // Fall through to the verified WM_CLASS fallback.
        }
        // Fallback for compositors/versions without gtk-application-id.
        try {
            const wmClass = win.get_wm_class();
            return wmClass === APP_ID || wmClass === APP_WMCLASS ||
                   wmClass === APP_WMCLASS_LOWER;
        } catch (_e) {
            return false;
        }
    }

    _watchWindow(win) {
        if (!win || this._watched.has(win))
            return;
        const ids = [];
        // Application id and WM_CLASS can arrive after window-created.
        ids.push(win.connect('notify', () => this._reconsider(win)));
        ids.push(win.connect('unmanaged', () => this._forgetWindow(win)));
        this._watched.set(win, ids);
        this._reconsider(win);
    }

    _reconsider(win) {
        if (!this._watched || !this._watched.has(win))
            return;
        if (this._isShelfside(win)) {
            if (!this._above.has(win)) {
                try {
                    win.make_above();
                    this._above.add(win);
                } catch (_e) {
                    // Not a managed top-level window.
                }
            }
        } else if (this._above.has(win)) {
            this._unmakeAbove(win);
        }
    }

    _unmakeAbove(win) {
        if (!this._above || !this._above.has(win))
            return;
        try {
            win.unmake_above();
        } catch (_e) {
            // Window may already be gone.
        }
        this._above.delete(win);
    }

    _forgetWindow(win) {
        if (!this._watched || !this._watched.has(win))
            return;
        const ids = this._watched.get(win);
        for (const id of ids) {
            try {
                win.disconnect(id);
            } catch (_e) {
                // Window may already be gone.
            }
        }
        this._watched.delete(win);
        this._unmakeAbove(win);
    }

    _shelfsideWindows() {
        const windows = [];
        for (const actor of global.get_window_actors()) {
            const win = actor.get_meta_window();
            if (win && this._isShelfside(win))
                windows.push(win);
        }
        return windows;
    }

    _toggle() {
        const windows = this._shelfsideWindows();
        if (windows.length === 0) {
            this._launch();
            return;
        }
        const focus = global.display.get_focus_window();
        const target = windows.includes(focus) ? focus : windows[windows.length - 1];
        if (target.appears_focused)
            target.minimize();
        else
            target.activate(global.get_current_time());
    }

    _launch() {
        // Do not assume GNOME Shell's PATH contains ~/.local/bin.
        const candidates = [
            GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'shelfside']),
        ];
        const fromPath = GLib.find_program_in_path('shelfside');
        if (fromPath)
            candidates.push(fromPath);
        const executable = candidates.find(
            path => GLib.file_test(path, GLib.FileTest.IS_EXECUTABLE));
        if (!executable) {
            Main.notify(
                'Shelfside',
                'Could not find the shelfside executable. Run install.sh first.');
            return;
        }
        try {
            Gio.Subprocess.new([executable, '--toggle'], Gio.SubprocessFlags.NONE);
        } catch (e) {
            Main.notify('Shelfside', `Could not launch Shelfside: ${e.message}`);
        }
    }
}