import QtQuick
import App 1.0

// Modal keyboard picker for assigning a keyboard key (optionally with Ctrl/Shift/
// Alt/Meta) to a mouse button. The keyboard itself is the Macros tab's KeyGrid, so
// both offer the same keys. Emits picked("key:<combo>") and closes.
//
// Parent it to a full-page Item; set `active = true` to open.
Item {
    id: kp
    anchors.fill: parent
    z: 1000
    property bool active: false
    signal picked(string spec)
    visible: active

    function close() { kp.active = false; grid.clearMods() }

    // Dim backdrop; a click outside the panel closes. MouseAreas, not TapHandlers:
    // a TapHandler only watches the click and lets it through to what's underneath,
    // so a click on Ctrl would also count as a click on the backdrop (#96).
    Rectangle {
        anchors.fill: parent; color: "#B3000000"
        MouseArea { anchors.fill: parent; onClicked: kp.close() }
    }

    // panel
    Rectangle {
        anchors.centerIn: parent
        color: Theme.card; border.color: Theme.cardBorder; border.width: 1; radius: Theme.radius
        width: col.width + 40; height: col.height + 40
        MouseArea { anchors.fill: parent }          // keeps clicks from reaching the backdrop

        Text {                             // close ✕
            anchors.top: parent.top; anchors.topMargin: 12
            anchors.right: parent.right; anchors.rightMargin: 14
            text: "✕"; color: Theme.textDim; font.pixelSize: Theme.fontM
            TapHandler { onTapped: kp.close() }
        }

        Column {
            id: col
            anchors.centerIn: parent
            spacing: 12
            Text {
                text: qsTranslate("UI", "Assign a key"); color: Theme.text
                font.family: Theme.fontFamily; font.pixelSize: Theme.fontL; font.weight: Font.DemiBold
            }
            KeyGrid {
                id: grid
                onPicked: function (combo) { kp.picked("key:" + combo); kp.close() }
            }
        }
    }
}
