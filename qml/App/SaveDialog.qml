import QtQuick
import QtQuick.Dialogs

// A save dialog that opens with a dated name filled in (save_names.py).
FileDialog {
    fileMode: FileDialog.SaveFile
    function openFor(what) {
        var name = bridge.suggestFileName(currentFolder, what, defaultSuffix)
        selectedFile = currentFolder + "/" + encodeURIComponent(name)
        open()
        bridge.showFileName(name)
    }
}
