import QtQuick

// Connection + battery + firmware readout, plus a wrong-mode warning.
// `compact` (narrow windows) drops the firmware text and shrinks the wrong-mode
// warning to a bare ⚠ so the settings gear never gets pushed off the bar.
Row {
    property bool compact: false
    spacing: compact ? 8 : 14

    // Connection dot
    Row {
        spacing: 6
        anchors.verticalCenter: parent.verticalCenter
        Rectangle {
            width: 9; height: 9; radius: 5
            anchors.verticalCenter: parent.verticalCenter
            color: bridge.connected ? Theme.ok : Theme.textFaint
        }
        Text {
            text: bridge.connected ? qsTranslate("UI", "Connected") : qsTranslate("UI", "Searching…")
            color: Theme.textDim
            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    // Battery (hidden on wired-only controllers with no battery). A pad that
    // charges without reporting its level (Nova 2 Lite, Super Nova) reads
    // "⚡ Charging" rather than a made-up percentage.
    Text {
        visible: bridge.connected && bridge.hasBattery
                 && (bridge.batteryKnown || bridge.charging)
        anchors.verticalCenter: parent.verticalCenter
        text: !bridge.batteryKnown
              ? (bridge.charging ? "⚡ " + qsTranslate("UI", "Charging") : "")
              : (bridge.charging ? "⚡ " : "") + bridge.battery + "%"
        color: bridge.batteryKnown && bridge.battery <= 15 && !bridge.charging
               ? Theme.accent : Theme.textDim
        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
    }

    // Firmware + connection kind (hidden when compact to reclaim space). The
    // "Wired / Wireless" tag tells a controller apart from its 2.4GHz dongle at a
    // glance — the version alone doesn't, and it matters before flashing.
    Text {
        visible: bridge.firmware.length > 0 && !parent.compact
        anchors.verticalCenter: parent.verticalCenter
        text: "fw " + bridge.firmware
              + (bridge.connectionKind.length ? " · " + qsTranslate("UI", bridge.connectionKind) : "")
        color: bridge.onDongle ? Theme.warn : Theme.textFaint
        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
    }

    // Wrong-mode warning: a compact ⚠ chip that never grows the bar (so it can't
    // push the settings gear off-screen); the full guidance shows on hover.
    Item {
        visible: bridge.connected && !bridge.modeOk
        anchors.verticalCenter: parent.verticalCenter
        implicitWidth: 26; implicitHeight: 22
        Rectangle {
            id: warnChip
            anchors.fill: parent
            radius: 6; color: "#3A2A14"; border.color: Theme.warn; border.width: 1
            Text {
                anchors.centerIn: parent
                text: "⚠"
                color: Theme.warn
                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
            }
            HoverHandler { id: warnHov }
        }
        Rectangle {
            visible: warnHov.hovered
            z: 1000
            width: 240; height: wtip.implicitHeight + 20
            radius: Theme.radiusSm
            color: Theme.card; border.color: Theme.cardBorder; border.width: 1
            y: warnChip.height + 8
            x: warnChip.width - width       // hug the right edge of the bar
            Text {
                id: wtip
                anchors.fill: parent; anchors.margins: 10
                text: bridge.modeMessage
                color: Theme.text; wrapMode: Text.WordWrap
                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                lineHeight: 1.2
            }
        }
    }
}
