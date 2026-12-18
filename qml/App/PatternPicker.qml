import QtQuick
import App 1.0

// Settings → Background: the pattern tiles and the chosen pattern's controls.
Column {
    id: root
    spacing: 10

    component Label: Text {
        color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
    }
    component Tile: Item {
        id: tile
        property string name: ""
        property var pattern: null
        readonly property bool sel: Patterns.current === (pattern ? pattern.id : "")
        // a long name wraps onto a second line; the Flow row takes the tallest tile
        width: Math.floor((root.width - 32) / 5); height: 64 + tileLabel.height
        Rectangle {
            width: parent.width; height: 60; radius: Theme.radiusSm
            color: Theme.bg
            border.width: tile.sel || hov.hovered ? 2 : 1
            border.color: tile.sel ? Theme.accent : hov.hovered ? Theme.textDim : Theme.cardBorder
            PatternBackground { anchors.fill: parent; anchors.margins: 3; pattern: tile.pattern; detail: 4 }
        }
        Label {
            id: tileLabel
            y: 64; width: parent.width; horizontalAlignment: Text.AlignHCenter; text: tile.name
            wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            color: tile.sel ? Theme.text : Theme.textDim
        }
        HoverHandler { id: hov; cursorShape: Qt.PointingHandCursor }
        TapHandler { onTapped: Patterns.current = tile.pattern ? tile.pattern.id : "" }
    }
    component Percent: Row {
        id: pct
        property string label: ""
        property real value: 0
        property real from: 0
        property real to: 1
        signal moved(real v)
        width: root.width; spacing: 8
        Label { text: pct.label; width: 72; elide: Text.ElideRight; anchors.verticalCenter: parent.verticalCenter }
        AccentSlider {
            width: pct.width - 130; anchors.verticalCenter: parent.verticalCenter
            from: pct.from; to: pct.to; integer: false; value: pct.value
            onMoved: function (v) { pct.moved(v) }
        }
        Label {
            text: Math.round(pct.value * 100) + "%"; width: 40
            horizontalAlignment: Text.AlignRight; anchors.verticalCenter: parent.verticalCenter
        }
    }

    Label { text: qsTranslate("UI", "Patterns") }
    Label {
        visible: GraphicsInfo.api === GraphicsInfo.Software
        width: parent.width; wrapMode: Text.WordWrap; color: Theme.warn
        text: qsTranslate("UI", "Patterns need graphics acceleration, which isn't available here.")
    }
    Flow {
        width: parent.width; spacing: 8
        Tile { name: qsTranslate("UI", "None") }
        Repeater {
            model: Patterns.all
            delegate: Tile {
                required property var modelData
                name: modelData.name
                pattern: Patterns.settings(modelData.id)
            }
        }
    }
    Column {
        visible: Patterns.active !== null
        width: parent.width; spacing: 10
        Flow {
            width: parent.width; spacing: 8
            Repeater {
                model: 4
                delegate: ColorField {
                    required property int index
                    width: Math.floor((root.width - 24) / 4)
                    label: qsTranslate("UI", "Color %1").arg(index + 1)
                    value: Patterns.active ? Patterns.active.colors[index] : "black"
                    onPicked: function (c) { Patterns.setColor(index, c) }
                }
            }
        }
        Flow {
            width: parent.width; spacing: 8
            PillButton { label: qsTranslate("UI", "Shuffle"); onClicked: Patterns.shuffle() }
            PillButton { label: qsTranslate("UI", "Match theme"); onClicked: Patterns.matchTheme() }
            PillButton { label: qsTranslate("UI", "Reset pattern"); onClicked: Patterns.reset() }
        }
        Percent {
            label: qsTranslate("UI", "Size"); from: 0.4; to: 2.5
            value: Patterns.active ? Patterns.active.size : 1
            onMoved: function (v) { Patterns.set("size", v) }
        }
        Percent {
            label: qsTranslate("UI", "Dim")
            value: Patterns.active ? Patterns.active.dim : 0
            onMoved: function (v) { Patterns.set("dim", v) }
        }
    }
}
