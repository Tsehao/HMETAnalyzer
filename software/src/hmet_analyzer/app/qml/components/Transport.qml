import QtQuick
import QtQuick.Layouts
import Theme

// Media transport row (mockup .transport): play / pause, frame step, optional
// skip, times, scrub bar, speed selector and optional In / Out marks.
// Keyboard (when the row has focus): Left / Right step one frame, Space toggles play.
Item {
    id: root

    property bool playing: false
    property real position: 0              // 0..1
    property string currentTimeText: "00:00.00"
    property string endTimeText: "00:00.00"
    property string frameText: ""          // e.g. "Frame 1204"; hidden when empty
    property int speedIndex: 1
    property var speedLabels: ["0.5×", "1×", "2×"]
    property bool showSkip: false
    property bool showInOut: false
    property bool forceFocus: false

    signal playToggled()
    signal seekRequested(real pos)
    signal speedChanged(int index)
    signal stepRequested(int delta)
    signal skipRequested(int direction)
    signal markInRequested()
    signal markOutRequested()

    // Pulse the frame counter once (C4): primary colour, fading back over motion.fast.
    function pulseFrame() {
        frameLabel.color = Theme.primary
        frameFlash.restart()
    }

    function step(delta) {
        root.pulseFrame()
        root.stepRequested(delta)
    }

    implicitWidth: 480
    implicitHeight: Math.max(44, row.implicitHeight + 2 * Theme.sp2)
    opacity: enabled ? 1 : 0.45

    activeFocusOnTab: true
    FocusRing {
        target: root
        shown: root.activeFocus || root.forceFocus
        targetRadius: Theme.rMd
    }

    Keys.onLeftPressed: function (event) { root.step(-1); event.accepted = true }
    Keys.onRightPressed: function (event) { root.step(1); event.accepted = true }
    Keys.onSpacePressed: function (event) { root.playToggled(); event.accepted = true }

    RowLayout {
        id: row
        anchors {
            left: parent.left
            right: parent.right
            verticalCenter: parent.verticalCenter
            leftMargin: Theme.sp3
            rightMargin: Theme.sp3
        }
        spacing: Theme.sp2

        IconButton {
            visible: root.showSkip
            icon: "skip-back"
            tooltip: qsTr("Back 5 s")
            onClicked: root.skipRequested(-1)
        }

        // Play / pause: 36 px round primary button (C1 icon morph).
        Rectangle {
            id: playBtn
            Layout.preferredWidth: 36
            Layout.preferredHeight: 36
            Layout.alignment: Qt.AlignVCenter
            radius: height / 2
            color: playArea.containsMouse ? Theme.primaryHover : Theme.primary
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

            PlayPauseIcon {
                anchors.centerIn: parent
                playing: root.playing
                color: Theme.textOnPrimary
                size: 16
            }

            MouseArea {
                id: playArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.playToggled()
            }
        }

        IconButton {
            icon: "step-back"
            tooltip: qsTr("Previous frame")
            onClicked: root.step(-1)
        }
        IconButton {
            icon: "step-fwd"
            tooltip: qsTr("Next frame")
            onClicked: root.step(1)
        }

        Text {
            id: frameLabel
            visible: root.frameText !== ""
            text: root.frameText
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
            Layout.minimumWidth: implicitWidth
        }

        // C4 frame counter pulse: colour set to primary above, then animated back.
        ColorAnimation {
            id: frameFlash
            target: frameLabel
            property: "color"
            to: Theme.textPrimary
            duration: Theme.motion.fast // C4 frame pulse
        }

        Text {
            id: curTime
            text: root.currentTimeText
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
            Layout.minimumWidth: 64
        }

        ScrubBar {
            Layout.fillWidth: true
            Layout.minimumWidth: 80
            Layout.preferredHeight: 16
            value: root.position
            onSeekRequested: (pos) => root.seekRequested(pos)
        }

        Text {
            id: endTime
            text: root.endTimeText
            color: Theme.textMuted
            horizontalAlignment: Text.AlignRight
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
            Layout.minimumWidth: 64
        }

        // C7 speed selector: Segmented pill slide is provided by Segmented (B3).
        Segmented {
            model: root.speedLabels
            currentIndex: root.speedIndex
            onActivated: (index) => {
                root.speedIndex = index
                root.speedChanged(index)
            }
        }

        Button {
            visible: root.showInOut
            variant: "secondary"
            size: "sm"
            text: qsTr("In")
            onClicked: root.markInRequested()
        }
        Button {
            visible: root.showInOut
            variant: "secondary"
            size: "sm"
            text: qsTr("Out")
            onClicked: root.markOutRequested()
        }

        IconButton {
            visible: root.showSkip
            icon: "skip-fwd"
            tooltip: qsTr("Forward 5 s")
            onClicked: root.skipRequested(1)
        }
    }
}
