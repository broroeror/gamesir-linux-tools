import QtQuick
import QtQuick.Controls as QQC
import App 1.0

// Settings → Game profiles: while a chosen game runs, switch the controller and
// the mouse to that game's profile, and back when it closes (game_profiles.py).
// Shown only where the app provides `gameProfiles` (Linux).
Column {
    id: root
    spacing: 10

    readonly property bool hasMouse: typeof mouse !== "undefined" && mouse !== null
    readonly property var mouseProfiles: hasMouse
        ? mouse.profiles.filter(function (p) { return p.enabled !== false }) : []
    readonly property int padProfiles: bridge.profileCount > 0 ? bridge.profileCount : 4

    function padModel(first) {
        var m = [first || qsTranslate("UI", "Don't change")]
        for (var i = 1; i <= padProfiles; i++) m.push(qsTranslate("UI", "Profile %1").arg(i))
        return m
    }
    function mouseModel(selected, first) {
        var m = [first || qsTranslate("UI", "Don't change")]
        var found = false
        for (var i = 0; i < mouseProfiles.length; i++) {
            m.push(mouseProfiles[i].label)
            if (mouseProfiles[i].sector === selected) found = true
        }
        if (selected > 0 && !found) m.push(qsTranslate("UI", "Profile %1").arg(selected))
        return m
    }
    function mouseIndex(selected) {
        if (selected <= 0) return 0
        for (var i = 0; i < mouseProfiles.length; i++)
            if (mouseProfiles[i].sector === selected) return i + 1
        return mouseProfiles.length + 1
    }
    function mouseSector(index, selected) {
        if (index <= 0) return 0
        return index <= mouseProfiles.length ? mouseProfiles[index - 1].sector : selected
    }

    Row {
        width: parent.width; spacing: 12
        ToggleSwitch {
            id: gameSw
            objectName: "gameProfilesToggle"
            anchors.verticalCenter: parent.verticalCenter
            checked: gameProfiles.enabled
            onToggled: gameProfiles.setEnabled(gameSw.checked)
        }
        Text {
            width: parent.width - 60; wrapMode: Text.WordWrap
            anchors.verticalCenter: parent.verticalCenter
            text: qsTranslate("UI", "Switch the controller and mouse to a game's profile while it runs, and back when it closes.")
            color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
        }
    }

    Column {
        width: parent.width; spacing: 10
        visible: gameProfiles.enabled

        Text {
            visible: background.trayAvailable && !background.closeToTray
            width: parent.width; wrapMode: Text.WordWrap
            text: qsTranslate("UI", "Deadband has to be running for this. Turn on “Keep running in the tray” so closing the window doesn't stop it.")
            color: Theme.warn; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
        }
        Text {
            visible: bridge.connected && !gameProfiles.controllerSwitchable
            width: parent.width; wrapMode: Text.WordWrap
            text: qsTranslate("UI", "This controller can't switch profiles from the computer, so game profiles leave it alone.")
            color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
        }
        Text {
            visible: gameProfiles.activeGame.length > 0
            width: parent.width; wrapMode: Text.WordWrap
            text: qsTranslate("UI", "Playing now: %1").arg(gameProfiles.activeGame)
            color: Theme.ok; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
            font.weight: Font.DemiBold
        }
        Text {
            visible: gameProfiles.rules.length === 0
            width: parent.width; wrapMode: Text.WordWrap
            text: qsTranslate("UI", "No games yet. Add one, then choose a profile for each device.")
            color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
        }

        // What the devices go to once no game is running
        Rectangle {
            objectName: "gameDefaults"
            width: root.width
            height: defCol.implicitHeight + 20
            radius: 8; color: Theme.card
            border.color: Theme.cardBorder; border.width: 1
            Column {
                id: defCol
                x: 10; y: 10; width: parent.width - 20
                spacing: 8
                Text {
                    width: parent.width; height: 20; verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    text: qsTranslate("UI", "When no game is running")
                    color: Theme.textDim; font.family: Theme.fontFamily
                    font.pixelSize: Theme.fontM; font.weight: Font.DemiBold
                }
                Flow {
                    width: parent.width; spacing: 8
                    DropdownButton {
                        label: qsTranslate("UI", "Controller")
                        model: root.padModel(qsTranslate("UI", "Back to previous"))
                        currentIndex: Math.min(gameProfiles.defaults.controller || 0, root.padProfiles)
                        onActivated: index => gameProfiles.setDefaultProfile("controller", index)
                    }
                    DropdownButton {
                        visible: root.mouseProfiles.length > 0 || (gameProfiles.defaults.mouse || 0) > 0
                        label: qsTranslate("UI", "Mouse")
                        model: root.mouseModel(gameProfiles.defaults.mouse || 0, qsTranslate("UI", "Back to previous"))
                        currentIndex: root.mouseIndex(gameProfiles.defaults.mouse || 0)
                        onActivated: index => gameProfiles.setDefaultProfile(
                            "mouse", root.mouseSector(index, gameProfiles.defaults.mouse || 0))
                    }
                }
            }
        }

        Repeater {
            model: gameProfiles.rules
            delegate: Rectangle {
                id: ruleRow
                required property var modelData
                readonly property bool playing: modelData.key === gameProfiles.activeKey
                width: root.width
                height: ruleCol.implicitHeight + 20
                radius: 8; color: Theme.card
                border.color: playing ? Theme.ok : Theme.cardBorder
                border.width: 1
                Column {
                    id: ruleCol
                    x: 10; y: 10; width: parent.width - 20
                    spacing: 8
                    Item {
                        width: parent.width; height: 20
                        Text {
                            anchors.left: parent.left; anchors.right: removeBtn.left
                            anchors.rightMargin: 12; anchors.verticalCenter: parent.verticalCenter
                            elide: Text.ElideRight
                            text: ruleRow.modelData.name
                            color: Theme.text; font.family: Theme.fontFamily
                            font.pixelSize: Theme.fontM; font.weight: Font.DemiBold
                        }
                        Text {
                            id: removeBtn
                            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            text: qsTranslate("UI", "Remove")
                            color: removeHov.hovered ? Theme.warn : Theme.textDim
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                            HoverHandler { id: removeHov; cursorShape: Qt.PointingHandCursor }
                            TapHandler { onTapped: gameProfiles.removeRule(ruleRow.modelData.key) }
                        }
                    }
                    Flow {
                        width: parent.width; spacing: 8
                        DropdownButton {
                            label: qsTranslate("UI", "Controller")
                            model: root.padModel()
                            currentIndex: Math.min(ruleRow.modelData.controller, root.padProfiles)
                            onActivated: index => gameProfiles.setDeviceProfile(ruleRow.modelData.key, "controller", index)
                        }
                        DropdownButton {
                            visible: root.mouseProfiles.length > 0 || ruleRow.modelData.mouse > 0
                            label: qsTranslate("UI", "Mouse")
                            model: root.mouseModel(ruleRow.modelData.mouse)
                            currentIndex: root.mouseIndex(ruleRow.modelData.mouse)
                            onActivated: index => gameProfiles.setDeviceProfile(
                                ruleRow.modelData.key, "mouse", root.mouseSector(index, ruleRow.modelData.mouse))
                        }
                    }
                }
            }
        }

        PillButton {
            objectName: "addGameButton"
            label: qsTranslate("UI", "Add a game")
            onClicked: { gameProfiles.refreshLists(); search.text = ""; picker.open() }
        }
    }

    QQC.Popup {
        id: picker
        parent: QQC.Overlay.overlay
        anchors.centerIn: parent
        width: Math.min(480, parent ? parent.width - 40 : 480)
        height: Math.min(520, parent ? parent.height - 40 : 520)
        modal: true; padding: 14
        closePolicy: QQC.Popup.CloseOnPressOutside | QQC.Popup.CloseOnEscape
        background: Rectangle {
            color: Theme.card; radius: 10
            border.color: Theme.cardBorder; border.width: 1
        }

        readonly property string q: search.text.trim().toLowerCase()
        readonly property var steamHits: gameProfiles.steamGames.filter(function (g) {
            return picker.q === "" || g.name.toLowerCase().indexOf(picker.q) >= 0 })
        readonly property var programHits: gameProfiles.runningPrograms.filter(function (p) {
            return picker.q === "" || p.indexOf(picker.q) >= 0 })

        contentItem: Column {
            spacing: 10
            Text {
                id: pickTitle
                text: qsTranslate("UI", "Add a game")
                color: Theme.text; font.family: Theme.fontFamily
                font.pixelSize: Theme.fontL; font.weight: Font.DemiBold
            }
            Rectangle {
                width: parent.width; height: 34; radius: 8
                color: Theme.bg; border.color: search.activeFocus ? Theme.accent : Theme.cardBorder
                border.width: 1
                TextInput {
                    id: search
                    anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10
                    verticalAlignment: TextInput.AlignVCenter
                    color: Theme.text; font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                    selectByMouse: true; clip: true
                    focus: picker.opened
                }
                Text {
                    anchors.left: parent.left; anchors.leftMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    visible: search.text.length === 0
                    text: qsTranslate("UI", "Search")
                    color: Theme.textFaint; font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                }
            }
            QQC.ScrollView {
                id: pickScroll
                width: parent.width
                height: parent.height - pickTitle.height - 10 - 34 - 10 - closeRow.height - 10
                clip: true
                contentWidth: availableWidth
                FastWheel { flick: pickScroll.contentItem }
                Column {
                    width: pickScroll.availableWidth
                    spacing: 2
                    component PickHeader: Text {
                        topPadding: 6; bottomPadding: 2
                        color: Theme.textDim; font.family: Theme.fontFamily
                        font.pixelSize: Theme.fontS; font.weight: Font.DemiBold
                    }
                    component PickRow: Rectangle {
                        id: pr
                        property string text: ""
                        signal picked()
                        width: parent ? parent.width : 0; height: 30; radius: 6
                        color: prHov.hovered ? Theme.cardHover : "transparent"
                        Text {
                            anchors.left: parent.left; anchors.leftMargin: 10
                            anchors.right: parent.right; anchors.rightMargin: 10
                            anchors.verticalCenter: parent.verticalCenter
                            elide: Text.ElideRight
                            text: pr.text; color: Theme.text
                            font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
                        }
                        HoverHandler { id: prHov }
                        TapHandler { onTapped: pr.picked() }
                    }

                    PickRow {
                        visible: picker.q.length > 0 && picker.programHits.indexOf(picker.q) < 0
                        text: qsTranslate("UI", "Add program “%1”").arg(search.text.trim())
                        onPicked: { gameProfiles.addProgram(search.text); picker.close() }
                    }
                    PickHeader {
                        visible: picker.steamHits.length > 0
                        text: qsTranslate("UI", "Steam games")
                    }
                    Repeater {
                        model: picker.steamHits
                        delegate: PickRow {
                            required property var modelData
                            text: modelData.name
                            onPicked: { gameProfiles.addSteamGame(modelData.appid, modelData.name); picker.close() }
                        }
                    }
                    PickHeader {
                        visible: picker.programHits.length > 0
                        text: qsTranslate("UI", "Running programs")
                    }
                    Repeater {
                        model: picker.programHits
                        delegate: PickRow {
                            required property string modelData
                            text: modelData
                            onPicked: { gameProfiles.addProgram(modelData); picker.close() }
                        }
                    }
                }
            }
            Item {
                id: closeRow
                width: parent.width; height: 32
                PillButton {
                    anchors.right: parent.right
                    label: qsTranslate("UI", "Close")
                    onClicked: picker.close()
                }
            }
        }
    }
}
