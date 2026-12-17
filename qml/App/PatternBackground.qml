import QtQuick
import App 1.0

// Draws one pattern. `pattern` is Patterns.settings(id). The layer keeps the
// drawn result, so the shader runs again only when something about it changes.
ShaderEffect {
    property var pattern: null
    property int detail: 1      // above 1: draw larger and scale down, for small previews
    readonly property var _c: pattern ? pattern.colors : ["#000", "#000", "#000", "#000"]
    property real kind: pattern ? pattern.kind : 0
    property real scale_: 1 / (pattern ? pattern.size : 1)
    property real seed: pattern ? pattern.seed : 1
    property vector2d res: Qt.vector2d(Math.max(1, width), Math.max(1, height))
    property color c0: _c[0]
    property color c1: _c[1]
    property color c2: _c[2]
    property color c3: _c[3]
    visible: pattern !== null
    vertexShader: Qt.resolvedUrl("patterns.vert.qsb")
    fragmentShader: Qt.resolvedUrl("patterns.frag.qsb")
    layer.enabled: visible
    layer.textureSize: detail > 1 ? Qt.size(width * detail, height * detail) : Qt.size(0, 0)
    layer.smooth: detail > 1
    layer.mipmap: detail > 1
}
