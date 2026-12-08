import QtQuick
import Theme

// Loading cue over a light panel (a table that is being refilled): the project-loading
// orbit in the primary colour, centred on a soft surface veil, with an optional caption.
// Fades in and out; takes the clicks while shown. See VideoLoadingOverlay for dark video.
Rectangle {
    id: root

    property bool active: false
    property string text: ""

    anchors.fill: parent
    color: Qt.rgba(Theme.bgSurface.r, Theme.bgSurface.g, Theme.bgSurface.b, 0.97)
    radius: parent && parent.radius !== undefined ? parent.radius : 0
    z: 50
    opacity: active ? 1 : 0
    visible: opacity > 0
    Behavior on opacity { NumberAnimation { duration: Theme.fade(Theme.motion.base) } }

    MouseArea {
        anchors.fill: parent
        enabled: root.active
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onWheel: (wheel) => wheel.accepted = true
    }

    Column {
        anchors.centerIn: parent
        spacing: Theme.sp2
        scale: Math.min(1, Math.max(0.5, Math.min(root.width / 320, root.height / 200)))

        OrbitLoader {
            objectName: "panelLoadingOrbit"
            anchors.horizontalCenter: parent.horizontalCenter
            visible: root.visible
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: root.text !== ""
            text: root.text
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
        }
    }
}
