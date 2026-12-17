import QtQuick
import QtQuick.Dialogs
import QtCore
import App 1.0

// Back up / restore the whole G502 X (every profile, macro and Toggle macro) to
// one JSON file. Drives mouse.exportBackup / importBackup.
Column {
    id: panel
    spacing: 12
    property string status: ""
    property bool statusOk: true

    Connections {
        target: mouse
        function onBackupStatus(ok, msg) { panel.status = msg; panel.statusOk = ok }
    }

    Text {
        width: parent.width; wrapMode: Text.WordWrap
        text: qsTranslate("UI", "Save all five mouse profiles and every macro to one file, or put a saved file back. Restoring replaces everything on the mouse; its current setup is saved first.")
        color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
    }
    Flow {
        width: parent.width; spacing: 8
        PillButton {
            label: qsTranslate("UI", "Back up to file…")
            highlight: true
            enabled: !mouse.busy && !mouse.needsProfileSetup
            opacity: enabled ? 1 : 0.5
            onClicked: {
                saveDlg.selectedFile = saveDlg.currentFolder + "/" + mouse.defaultBackupName()
                saveDlg.open()
            }
        }
        PillButton {
            label: qsTranslate("UI", "Restore from file…")
            enabled: !mouse.busy
            opacity: enabled ? 1 : 0.5
            onClicked: openDlg.open()
        }
    }
    Text {
        visible: text.length > 0
        width: parent.width; wrapMode: Text.WordWrap
        text: mouse.busy ? mouse.applyStatus : panel.status
        color: mouse.busy ? Theme.textDim : panel.statusOk ? Theme.ok : Theme.accent
        font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
    }

    FileDialog {
        id: saveDlg
        fileMode: FileDialog.SaveFile
        title: qsTranslate("UI", "Save mouse backup")
        nameFilters: [qsTranslate("UI", "JSON files (*.json)")]
        defaultSuffix: "json"
        currentFolder: StandardPaths.writableLocation(StandardPaths.DocumentsLocation)
        onAccepted: mouse.exportBackup(selectedFile)
    }
    FileDialog {
        id: openDlg
        fileMode: FileDialog.OpenFile
        title: qsTranslate("UI", "Restore mouse backup")
        nameFilters: [qsTranslate("UI", "JSON files (*.json)")]
        onAccepted: mouse.importBackup(selectedFile)
    }
}
