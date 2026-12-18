import QtQuick
import QtQuick.Effects
import App 1.0

// README header: wordmark on the left, app pages fanned out on the right, over a
// topographic pattern background. Rendered by generate_shots.py, which crops the
// page cards from fresh shots into `headerParts` (a directory URL ending in /).
Rectangle {
    id: root
    width: 1440; height: 400
    color: "#0d0e12"
    clip: true

    // A screenshot crop as a rounded card with a soft shadow.
    component Card: Item {
        property alias source: img.source
        Image {
            id: img; anchors.fill: parent; visible: false
            smooth: true; mipmap: true; fillMode: Image.PreserveAspectCrop
        }
        Rectangle { id: mask; anchors.fill: parent; radius: 14; visible: false; layer.enabled: true }
        MultiEffect {
            anchors.fill: parent; source: img; maskEnabled: true; maskSource: mask
            shadowEnabled: true; shadowBlur: 0.8; shadowOpacity: 0.55; shadowVerticalOffset: 10
        }
        Rectangle {
            anchors.fill: parent; radius: 14; color: "transparent"
            border.color: "#33ffffff"; border.width: 1
        }
    }

    // The app's own curve editor on a card, set to the S-curve preset.
    component CurveCard: Rectangle {
        width: 228; height: 262; radius: 14
        color: Theme.card; border.color: "#33ffffff"; border.width: 1
        layer.enabled: true
        layer.effect: MultiEffect {
            shadowEnabled: true; shadowBlur: 0.8; shadowOpacity: 0.55; shadowVerticalOffset: 10
        }
        Column {
            x: 16; y: 14; spacing: 12
            Row {
                spacing: 8
                Rectangle {
                    width: 3; height: 15; radius: 1.5; color: Theme.accent
                    anchors.verticalCenter: parent.verticalCenter
                }
                Text {
                    text: "Response Curve"; color: Theme.text
                    font.family: Theme.fontFamily; font.pixelSize: 15; font.weight: Font.DemiBold
                }
            }
            CurveEditor {
                width: 196; height: 160; interactive: false; curveKind: 2; intensity: 100
                points: [[40, 77], [128, 128], [215, 179]]
            }
            Row {
                spacing: 6
                PillButton { label: "Linear" }
                PillButton { label: "S-Curve"; highlight: true }
            }
        }
    }

    PatternBackground {
        anchors.fill: parent
        pattern: ({kind: 4, size: 1.3, seed: 7,
                   colors: ["#101218", "#171a22", "#2a3040", "#E03A2F"]})
    }
    // darken behind the text, let the pattern show through behind the cards
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0.0; color: "#f00d0e12" }
            GradientStop { position: 0.45; color: "#c00d0e12" }
            GradientStop { position: 1.0; color: "#300d0e12" }
        }
    }

    Row {
        x: 72; anchors.verticalCenter: parent.verticalCenter; anchors.verticalCenterOffset: -22
        spacing: 24
        Image {
            source: headerAssets + "icon.png"; width: 98; height: 98
            smooth: true; mipmap: true; anchors.verticalCenter: parent.verticalCenter
        }
        Column {
            anchors.verticalCenter: parent.verticalCenter; spacing: 8
            Text {
                text: "DEADBAND"; color: "#F2F3F5"; font.family: Theme.fontFamily
                font.pixelSize: 60; font.weight: Font.Black; font.letterSpacing: 4.7
            }
            Text {
                text: "Controllers & mice, configured on Linux"; color: "#C9CCD3"
                font.family: Theme.fontFamily; font.pixelSize: 24
            }
        }
    }
    Text {
        x: 194; y: 262; color: "#9aa0ab"
        font.family: Theme.fontFamily; font.pixelSize: 18; font.letterSpacing: 0.3
        text: "Remaps · Stick curves · Lighting · Macros · Motion · Themes"
    }

    Card { source: headerParts + "pad.png"; width: 384; height: 278; x: 900; y: 36; z: 1 }
    CurveCard { x: 734; y: 104; rotation: -6; z: 2 }
    Card { source: headerParts + "mouse.png"; width: 196; height: 300; x: 1222; y: 22; rotation: 6; z: 2 }
    Card { source: headerParts + "macros.png"; width: 244; height: 165; x: 1050; y: 214; rotation: 2; z: 3 }
}
