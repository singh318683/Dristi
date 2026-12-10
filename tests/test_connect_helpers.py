"""connect.js must not call helper functions that this branch does not define (regression: androidShell/appShellName)."""
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
CONNECT = os.path.join(ROOT, "web", "connect.js")


def test_shell_helpers_are_defined_and_ios_only():
    js = open(CONNECT, encoding="utf-8").read()
    for name in ("nativeShell", "appShellName", "androidShell"):
        assert re.search(r"function\s+" + name + r"\s*\(", js), name + " is called but not defined"
    assert "return false;" in js[js.index("function androidShell"):js.index("function androidShell") + 120]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_no_undefined_helper_calls_in_connect_js():
    """Load connect.js in node with a minimal browser stub and fail on any ReferenceError."""
    script = r"""
const fs = require('fs');
const vm = require('vm');
const store = {};
const storage = {getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; }};
const noop = () => {};
const el = () => ({style: {}, classList: {add: noop, remove: noop, toggle: noop, contains: () => false}, setAttribute: noop, removeAttribute: noop,
  addEventListener: noop, appendChild: noop, querySelector: () => null, querySelectorAll: () => [], dataset: {}, hidden: true, innerHTML: ''});
const doc = {querySelector: () => null, querySelectorAll: () => [], getElementById: () => null, addEventListener: noop,
  createElement: el, body: el(), documentElement: el()};
const win = {addEventListener: noop, location: {search: '', hash: '', pathname: '/'}, sessionStorage: storage, localStorage: storage,
  navigator: {}, history: {replaceState: noop}, Capacitor: {isNativePlatform: () => true, getPlatform: () => 'ios'},
  matchMedia: () => ({matches: false, addEventListener: noop}), setTimeout, clearTimeout, setInterval, clearInterval};
win.window = win; win.document = doc;
const errors = [];
process.on('uncaughtException', e => errors.push(String(e)));
const ctx = vm.createContext(Object.assign(win, {console, document: doc}));
try { vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx); } catch (e) { errors.push(String(e)); }
setTimeout(() => {
  const bad = errors.filter(e => /ReferenceError/.test(e));
  if (bad.length) { console.log(bad.join('\n')); process.exit(1); }
  console.log('ok');
}, 300);
"""
    result = subprocess.run(["node", "-e", script, CONNECT], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
