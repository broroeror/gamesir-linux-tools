pragma Singleton
import QtQuick

// The background patterns (patterns.frag) and what the user did to them. Each
// pattern remembers its own colours, size, shuffle and dim. Main persists
// `current` and `json`.
QtObject {
    id: patterns

    property string current: ""        // pattern id, "" = none
    property string json: "{}"         // {id: {colors, size, seed, dim}}, changed fields only

    // In the shader's order: the index is its `kind`.
    readonly property var all: [
        { id: "tiedye",    name: qsTranslate("UI", "Tie-dye"),        dim: 0.50, colors: ["#e0332b", "#f2a516", "#2a9d5c", "#3454c5"] },
        { id: "shattered", name: qsTranslate("UI", "Shattered camo"), dim: 0.35, colors: ["#23262b", "#4a5058", "#7d858d", "#c0392b"] },
        { id: "woodland",  name: qsTranslate("UI", "Woodland camo"),  dim: 0.35, colors: ["#4b5a34", "#7c7348", "#3b2f22", "#15170f"] },
        { id: "digital",   name: qsTranslate("UI", "Digital camo"),   dim: 0.40, colors: ["#2e4057", "#4f6d8a", "#8fa6b8", "#141c27"] },
        { id: "topo",      name: qsTranslate("UI", "Topographic"),    dim: 0.00, colors: ["#0f1a17", "#16302a", "#2f7d62", "#7be0b0"] },
        { id: "marble",    name: qsTranslate("UI", "Liquid marble"),  dim: 0.45, colors: ["#10142b", "#3b2a7a", "#c2407e", "#f5c26b"] },
        { id: "aurora",    name: qsTranslate("UI", "Aurora"),         dim: 0.15, colors: ["#0b1226", "#2fd39a", "#3f8fe0", "#9a4fe0"] },
        { id: "lowpoly",   name: qsTranslate("UI", "Low poly"),       dim: 0.30, colors: ["#14213d", "#1f6f8b", "#48b89f", "#fca311"] },
        { id: "honeycomb", name: qsTranslate("UI", "Honeycomb"),      dim: 0.10, colors: ["#15171c", "#2a2f3a", "#e03a2f", "#ff7a3c"] },
        { id: "splatter",  name: qsTranslate("UI", "Paint splatter"), dim: 0.40, colors: ["#17181d", "#ff3d7f", "#21d4c2", "#ffd23f"] },
        { id: "synthwave", name: qsTranslate("UI", "Synthwave"),      dim: 0.10, colors: ["#1a1040", "#7a1f8a", "#ff3d9a", "#ffc145"] },
        { id: "damascus",  name: qsTranslate("UI", "Damascus steel"), dim: 0.45, colors: ["#1c1f25", "#5c6470", "#a9b2bd", "#ffffff"] },
        { id: "waves",     name: qsTranslate("UI", "Retro waves"),    dim: 0.45, colors: ["#3a2240", "#c8443c", "#ef8a3a", "#f4d58d"] }
    ]
    readonly property var _custom: { try { return JSON.parse(json) || {} } catch (e) { return {} } }
    readonly property var active: settings(current)          // null when none

    function indexOf(id) {
        for (var i = 0; i < all.length; i++) if (all[i].id === id) return i
        return -1
    }
    // {id, kind, colors, size, seed, dim} with the user's changes applied
    function settings(id) {
        var i = indexOf(id)
        if (i < 0) return null
        var c = _custom[id] || {}, d = all[i]
        return { id: id, kind: i,
                 colors: c.colors && c.colors.length === 4 ? c.colors : d.colors,
                 size: c.size > 0 ? c.size : 1, seed: c.seed > 0 ? c.seed : 1,
                 dim: c.dim >= 0 ? c.dim : d.dim }
    }
    function set(key, value) {
        if (!active) return
        var all = JSON.parse(JSON.stringify(_custom)), mine = all[current] || {}
        mine[key] = value; all[current] = mine
        json = JSON.stringify(all)
    }
    function setColor(i, c) {
        var cs = active.colors.slice(); cs[i] = c.toString(); set("colors", cs)
    }
    function shuffle() { set("seed", 1 + Math.floor(Math.random() * 9998)) }
    function matchTheme() {
        set("colors", [Theme.bg, Qt.lighter(Theme.track, 1.25), Theme.accent, Theme.textDim]
            .map(function (c) { return c.toString() }))
    }
    function reset() {
        var all = JSON.parse(JSON.stringify(_custom)); delete all[current]; json = JSON.stringify(all)
    }
    // A pattern from an imported theme file (checked in bridge.importTheme)
    function apply(p) {
        if (indexOf(p.id) < 0) return                          // from a newer Deadband
        current = p.id
        set("colors", p.colors); set("size", p.size); set("seed", p.seed); set("dim", p.dim)
    }
}
