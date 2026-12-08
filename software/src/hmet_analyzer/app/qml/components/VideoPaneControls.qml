import QtQuick
import QtQuick.Layouts
import Theme

// Compact controls under one video pane: play / pause, previous / next frame, a scrub
// bar and "Frame N / total". They move only that pane's video, for lining up two
// videos frame by frame (Sync page). The frame label keeps the width of its widest
// value, so the scrub bar does not shift while the number changes.
Item {
    id: root

    property bool playing: false
    property real position: 0          // 0..1
    property int frame: 0
    property int totalFrames: 0
    property color accent: Theme.primary
    property string playTooltip: qsTr("Play this video only")

    signal playToggled()
    signal stepRequested(int delta)
    signal seekRequested(real pos)

    implicitHeight: 32
    implicitWidth: 320
    opacity: enabled ? 1 : 0.45

    readonly property int lastFrame: Math.max(0, totalFrames - 1)
    readonly property string frameText: qsTr("Frame %1 / %2").arg(root.frame).arg(root.lastFrame)

    TextMetrics {
        id: widest
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
        font.weight: Font.DemiBold
        // Same digit count as the last frame, all 8s: the widest tabular figures.
        text: qsTr("Frame %1 / %2").arg(String(root.lastFrame).replace(/\d/g, "8")).arg(String(root.lastFrame).replace(/\d/g, "8"))
    }

    RowLayout {
        anchors.fill: parent
        spacing: Theme.sp1

        // Play / pause: 28 px round button. The pointer handlers sit on the still
        // item; nothing here moves under the pointer (QML_INTERACTION_RULES rule 1).
        Item {
            id: playBtn
            Layout.preferredWidth: 28
            Layout.preferredHeight: 28
            Layout.alignment: Qt.AlignVCenter

            Rectangle {
                anchors.fill: parent
                radius: height / 2
                color: playHover.hovered && root.enabled ? Qt.darker(root.accent, 1.12) : root.accent
                Behavior on color { ColorAnimation { duration: Theme.motion.fast } }
            }
            PlayPauseIcon {
                anchors.centerIn: parent
                playing: root.playing
                color: Theme.textOnPrimary
                size: 12
            }
            HoverHandler { id: playHover; enabled: root.enabled; cursorShape: Qt.PointingHandCursor }
            TapHandler { enabled: root.enabled; onTapped: root.playToggled() }

            Tooltip {
                target: playBtn
                text: root.playTooltip
                shown: playHover.hovered && tipTimer.done
            }
            Timer {
                id: tipTimer
                property bool done: false
                interval: 500
                running: playHover.hovered
                onRunningChanged: if (!running) done = false
                onTriggered: done = true
            }
        }

        IconButton {
            icon: "step-back"
            size: 28
            tooltip: qsTr("Previous frame")
            onClicked: root.stepRequested(-1)
        }
        IconButton {
            icon: "step-fwd"
            size: 28
            tooltip: qsTr("Next frame")
            onClicked: root.stepRequested(1)
        }

        ScrubBar {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            value: root.position
            onSeekRequested: (pos) => root.seekRequested(pos)
        }

        Text {
            Layout.preferredWidth: Math.ceil(widest.advanceWidth) + 2
            horizontalAlignment: Text.AlignRight
            text: root.frameText
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
    }
}
