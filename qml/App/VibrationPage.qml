import QtQuick
import QtQuick.Layouts

// Vibration strength (L/R) (+ the G7 Pro's trigger motors), staged through the
// config pending/save queue, plus a live rumble test (fires immediately).
// Poll rate used to live here; it's now the dropdown in the tab row (Main.qml).
Item {
    id: page
    property int trigL: 0
    property int trigR: 0
    property bool forceL: false
    property bool syncL: false
    property bool forceR: false
    property bool syncR: false
    property string testError: ""
    property bool testRunning: false

    // GIP pulses expire after 400 ms, so held triggers need periodic refreshes.
    Timer {
        objectName: "triggerRumbleTimer"
        interval: 50; repeat: true
        running: Qt.application.state === Qt.ApplicationActive
                 && page.visible && bridge.connected && bridge.profile > 0
                 && bridge.hasVibration && (!bridge.hasConfigSession || bridge.configClaimed)
                 && !page.testRunning
        onTriggered: bridge.rumbleTriggers(
            Math.round(bridge.leftTrigger * vibL.value * 255 / 100),
            Math.round(bridge.rightTrigger * vibR.value * 255 / 100),
            bridge.g7Layout ? Math.round(bridge.leftTrigger * trigLSlider.value * 255 / 100) : 0,
            bridge.g7Layout ? Math.round(bridge.rightTrigger * trigRSlider.value * 255 / 100) : 0)
        onRunningChanged: if (!running) bridge.rumbleTriggers(0, 0, 0, 0)
    }
    Component.onDestruction: bridge.rumbleTriggers(0, 0, 0, 0)

    function testMotor(motor, strength) {
        testError = ""
        testRunning = true
        bridge.rumbleMotorTest(motor, strength)
    }

    function seed() {
        var c = bridge.config
        if (c.vib_l === undefined) return
        vibL.value = c.vib_l; vibR.value = c.vib_r
        if (bridge.g7Layout) {
            trigL = c.vib_trigger_l; trigR = c.vib_trigger_r
            trigLSlider.value = c.vib_trigger_l; trigRSlider.value = c.vib_trigger_r
            forceL = c.vib_force_l; syncL = c.vib_sync_l
            forceR = c.vib_force_r; syncR = c.vib_sync_r
        }
    }
    Component.onCompleted: seed()
    Connections { target: bridge; function onConfigLoaded() { page.seed() } }
    Connections {
        target: bridge
        function onRumbleTestStatus(ok, message) {
            page.testRunning = false
            page.testError = ok ? "" : message
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 20
        anchors.bottomMargin: pbar.height + 30   // reserve bar space always (no reflow)
        spacing: 14

        Card {
            visible: !bridge.profile
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: 460
            title: qsTranslate("UI", "No profile selected")
            Text {
                width: parent.width; wrapMode: Text.WordWrap
                text: qsTranslate("UI", "Pick a profile (1–4) in the top bar to read and edit its settings.")
                color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontM
            }
        }

        ColumnLayout {
            visible: bridge.profile > 0
            Layout.alignment: Qt.AlignHCenter
            Layout.topMargin: 10
            Layout.preferredWidth: 460
            spacing: 16

            Card {
                title: qsTranslate("UI", "Vibration strength"); Layout.fillWidth: true
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    text: qsTranslate("UI", "Hold LT or RT to test the motors on that side. Pull further for stronger vibration, up to the strength below.")
                    color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                Row {
                    width: parent.width
                    Text { text: qsTranslate("UI", "Left"); color: Theme.textDim
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    Item { width: parent.width - 70; height: 1 }
                    Text { text: vibL.value + "%"; color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                }
                AccentSlider {
                    id: vibL; width: parent.width; from: 0; to: 100
                    stepSize: bridge.vibrationStep
                    onMoved: function(value) { bridge.setScalar("vib_l", value) }
                }
                PillButton {
                    objectName: "testLeftGrip"
                    visible: bridge.rumbleTestSupported
                    // The Super Nova's test pulse runs both motors whichever side
                    // it's sent for, so there it previews this slider's strength.
                    label: bridge.rumbleTestPerMotor ? qsTranslate("UI", "Test left grip (heavy motor)")
                                                     : qsTranslate("UI", "Test this strength")
                    enabled: !page.testRunning && vibL.value > 0
                             && (!bridge.g7Layout || bridge.configClaimed)
                    onClicked: page.testMotor("left", vibL.value)
                }
                Row {
                    width: parent.width
                    Text { text: qsTranslate("UI", "Right"); color: Theme.textDim
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    Item { width: parent.width - 70; height: 1 }
                    Text { text: vibR.value + "%"; color: Theme.text
                           font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                }
                AccentSlider {
                    id: vibR; width: parent.width; from: 0; to: 100
                    stepSize: bridge.vibrationStep
                    onMoved: function(value) { bridge.setScalar("vib_r", value) }
                }
                PillButton {
                    objectName: "testRightGrip"
                    visible: bridge.rumbleTestSupported
                    label: bridge.rumbleTestPerMotor ? qsTranslate("UI", "Test right grip (light motor)")
                                                     : qsTranslate("UI", "Test this strength")
                    enabled: !page.testRunning && vibR.value > 0
                             && (!bridge.g7Layout || bridge.configClaimed)
                    onClicked: page.testMotor("right", vibR.value)
                }
                // Xbox-style pads have ONE motor per grip: a heavy one on the left and
                // a light one on the right. The old "big motor (left)" / "small motor
                // (right)" labels read as two of four, and a tester went looking for
                // the missing "big right" and "small left".
                Text {
                    width: parent.width; wrapMode: Text.WordWrap
                    text: qsTranslate("UI", "Each grip has one motor: a heavy one on the left and a light one on the right.")
                    color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                PillButton {
                    visible: bridge.rumbleTestSupported && bridge.rumbleTestPerMotor
                    label: qsTranslate("UI", "Test both grip motors")
                    enabled: !page.testRunning && (!bridge.g7Layout || bridge.configClaimed)
                    onClicked: {
                        page.testError = ""; page.testRunning = true
                        bridge.rumbleTest()
                    }
                }
            }

            Card {
                visible: bridge.g7Layout; title: qsTranslate("UI", "Trigger motors"); Layout.fillWidth: true
                // GameSir doesn't document what Force and Sync do, so say only what
                // was observed: with Force on, a trigger's test stays silent
                // (Amazon edition, 2026-10-06) -- it read as a broken test.
                Text {
                    visible: !bridge.seFullView
                    width: parent.width; wrapMode: Text.WordWrap
                    text: qsTranslate("UI", "A trigger's test can stay silent while its Force option is on.")
                    color: Theme.textDim; font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
                }
                // Sliders, like the grip motors above and every other controller's
                // vibration. These were 0/25/50/75/100 pills; the pad stores any
                // 0-100 value (60 written, read back and kept, 2026-10-01).
                Column {
                    width: parent.width; spacing: 6
                    Row {
                        width: parent.width
                        Text { text: qsTranslate("UI", "Left trigger"); color: Theme.textDim
                               font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                        Item { width: parent.width - 130; height: 1 }
                        Text { text: trigLSlider.value + "%"; color: Theme.text
                               font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    }
                    AccentSlider {
                        id: trigLSlider; width: parent.width; from: 0; to: 100
                        onMoved: function(value) {
                            page.trigL = value; bridge.setG7Extra("vib_trigger_l", value)
                        }
                    }
                    PillButton {
                        objectName: "testLeftTrigger"
                        label: qsTranslate("UI", "Test left trigger")
                        enabled: bridge.configClaimed && !page.testRunning && trigLSlider.value > 0
                        onClicked: page.testMotor("left_trigger", trigLSlider.value)
                    }
                    Row {
                        visible: !bridge.seFullView     // Force/Sync unmapped on the G7 SE
                        spacing: 16
                        Row { spacing: 6; Text { text: qsTranslate("UI", "Force"); color: Theme.textDim }
                            ToggleSwitch { checked: page.forceL
                                onToggled: { page.forceL = checked
                                             bridge.setG7Extra("vib_force_l", checked ? 1 : 0) } } }
                        Row { spacing: 6; Text { text: qsTranslate("UI", "Sync"); color: Theme.textDim }
                            ToggleSwitch { checked: page.syncL
                                onToggled: { page.syncL = checked
                                             bridge.setG7Extra("vib_sync_l", checked ? 1 : 0) } } }
                    }
                }
                Column {
                    width: parent.width; spacing: 6
                    Row {
                        width: parent.width
                        Text { text: qsTranslate("UI", "Right trigger"); color: Theme.textDim
                               font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                        Item { width: parent.width - 130; height: 1 }
                        Text { text: trigRSlider.value + "%"; color: Theme.text
                               font.family: Theme.fontFamily; font.pixelSize: Theme.fontS }
                    }
                    AccentSlider {
                        id: trigRSlider; width: parent.width; from: 0; to: 100
                        onMoved: function(value) {
                            page.trigR = value; bridge.setG7Extra("vib_trigger_r", value)
                        }
                    }
                    PillButton {
                        objectName: "testRightTrigger"
                        label: qsTranslate("UI", "Test right trigger")
                        enabled: bridge.configClaimed && !page.testRunning && trigRSlider.value > 0
                        onClicked: page.testMotor("right_trigger", trigRSlider.value)
                    }
                    Row {
                        visible: !bridge.seFullView     // Force/Sync unmapped on the G7 SE
                        spacing: 16
                        Row { spacing: 6; Text { text: qsTranslate("UI", "Force"); color: Theme.textDim }
                            ToggleSwitch { checked: page.forceR
                                onToggled: { page.forceR = checked
                                             bridge.setG7Extra("vib_force_r", checked ? 1 : 0) } } }
                        Row { spacing: 6; Text { text: qsTranslate("UI", "Sync"); color: Theme.textDim }
                            ToggleSwitch { checked: page.syncR
                                onToggled: { page.syncR = checked
                                             bridge.setG7Extra("vib_sync_r", checked ? 1 : 0) } } }
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                visible: page.testRunning || page.testError.length > 0
                text: page.testRunning ? qsTranslate("UI", "Testing…") : page.testError
                wrapMode: Text.WordWrap
                color: Theme.textDim
                font.family: Theme.fontFamily; font.pixelSize: Theme.fontS
            }

        }
        Item { Layout.fillHeight: true }
    }

    PendingBar {
        id: pbar
        anchors.left: parent.left; anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.leftMargin: 20; anchors.rightMargin: 20; anchors.bottomMargin: 20
    }
}
