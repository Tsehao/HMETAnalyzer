import QtQuick
import Theme
import components

// Fly-in for a batch that was just agreed (draft: #fx .pill). A dark label with the download icon and
// "N downloads" moves from the agree button to the task button over 600 ms, shrinks to 0.6 and fades
// to 0.2. Then labelDone() is emitted (the host opens the task panel) and 14 particles burst from the
// task button. finished() follows when the particles are gone; a safety timer guarantees it either way.
// The host shows this view only while play() runs and makes it transparent to the mouse.
Item {
    id: root

    property int count: 0
    // Start point (agree button centre) and the task button rectangle, in this view's coordinates.
    property real startX: 0
    property real startY: 0
    property real targetX: 0
    property real targetY: 0
    property real targetW: 0
    property real targetH: 0

    signal labelDone()
    signal finished()

    function play() {
        flyAnim.stop()
        safety.stop()
        burst.clear()
        label.scale = 1
        label.opacity = 1
        label.visible = true
        label.x = root.startX - label.width / 2
        label.y = root.startY
        safety.restart()
        flyAnim.restart()
    }

    function stop() {
        flyAnim.stop()
        safety.stop()
        burst.clear()
        label.visible = false
    }

    // Safety net: the host always gets finished(), even when an animation never ends.
    Timer {
        id: safety
        interval: 2500
        onTriggered: root.finished()
    }

    SequentialAnimation {
        id: flyAnim
        ParallelAnimation {
            NumberAnimation {
                target: label; property: "x"
                to: root.targetX + root.targetW / 2 - label.width / 2
                duration: Theme.dur(600)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized
            }
            NumberAnimation {
                target: label; property: "y"
                to: root.targetY
                duration: Theme.dur(600)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized
            }
            NumberAnimation {
                target: label; property: "scale"; to: 0.6
                duration: Theme.dur(600)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized
            }
            NumberAnimation {
                target: label; property: "opacity"; to: 0.2
                duration: Theme.dur(600)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.emphasized
            }
        }
        ScriptAction {
            script: {
                label.visible = false
                root.labelDone()
                burst.burstAt(root.targetX + root.targetW / 2, root.targetY + root.targetH / 2, 14)
            }
        }
    }

    ScatterBurst {
        id: burst
        anchors.fill: parent
        onDrained: root.finished()
    }

    Rectangle {
        id: label
        visible: false
        height: 34
        width: row.implicitWidth + 28
        radius: height / 2
        color: Theme.primary

        Row {
            id: row
            anchors.centerIn: parent
            spacing: 8
            Icon {
                anchors.verticalCenter: parent.verticalCenter
                name: "download"
                size: 16
                color: Theme.textOnPrimary
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: qsTr("%n download(s)", "", root.count)
                color: Theme.textOnPrimary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
                font.features: { "tnum": 1 }
            }
        }
    }
}
