import QtQuick
import Theme
import components

// Project-open loading card, shown in its own QQuickView over the welcome page
// (hmet_analyzer/app/qml/loading_overlay.py).  It repeats the card the welcome
// page draws itself: a still image of the page under a white veil, the title,
// the current stage and the orbit.  Only the shader orbit animates, so the
// card keeps moving while the GUI thread works on the project.
Rectangle {
    id: root

    required property var overlay

    color: Theme.bgCanvas

    Image {
        anchors.fill: parent
        source: root.overlay.backgroundUrl
        cache: false
        asynchronous: false
        fillMode: Image.Stretch
        smooth: true
    }

    Rectangle {
        anchors.fill: parent
        color: "#66FFFFFF"
    }

    Card {
        anchors.centerIn: parent
        width: 380

        Column {
            width: parent.width
            spacing: Theme.sp3

            Text {
                text: qsTr("Opening project")
                color: Theme.textPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsSection
                font.weight: Font.DemiBold
            }
            Text {
                width: parent.width
                wrapMode: Text.WordWrap
                text: root.overlay.stageText
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
            }
            Item {
                width: parent.width
                height: projectOrbit.height

                ShaderOrbitLoader {
                    id: projectOrbit
                    anchors.horizontalCenter: parent.horizontalCenter
                }
            }
        }
    }
}
