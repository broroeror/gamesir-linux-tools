import QtQuick
import QtQuick.Layouts
import App 1.0

// Tarantula Pro device info.
Item {
    id: page

    Text {
        visible: !t3.present
        anchors.centerIn: parent
        text: qsTranslate("UI", "Tarantula Pro not found. Plug its dongle in (XInput mode).")
        color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
    }

    ColumnLayout {
        visible: t3.present
        anchors.top: parent.top; anchors.left: parent.left; anchors.margins: 20
        width: Math.min(parent.width - 40, 640)
        spacing: 14

        Card {
            Layout.fillWidth: true
            title: qsTranslate("UI", "Controller")
            Repeater {
                model: [[qsTranslate("UI", "Model"), "GameSir Tarantula Pro (2.4 GHz dongle 3537:103e)"],
                        [qsTranslate("UI", "Firmware"), t3.firmware],
                        [qsTranslate("UI", "Battery"), t3.battery >= 0 ? t3.battery + "%" : "—"],
                        [qsTranslate("UI", "Address"), t3.mac]]
                delegate: Row {
                    required property var modelData
                    spacing: 10
                    Text { width: 230; text: modelData[0]; color: Theme.textDim
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    Text { text: modelData[1]; color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                }
            }
            PillButton { label: qsTranslate("UI", "Read again from the controller"); onClicked: t3.refresh() }
        }
    }
}
