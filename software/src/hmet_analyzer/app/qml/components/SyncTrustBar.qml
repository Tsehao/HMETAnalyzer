import QtQuick
import QtQuick.Layouts
import Theme

// One-row view of how much of the scene the time alignment actually verified.
Column {
    id: root

    property var segments: []       // [{start, end, kind: verified|estimated|frozen|outside}]
    property string summary: ""
    property bool canReview: false
    property real duration: 0       // seconds
    property real position: 0       // seconds

    signal seekRequested(real seconds)
    signal nextRequested()

    readonly property var legend: {
        const names = {
            verified: qsTr("Verified"),
            estimated: qsTr("Estimated, review"),
            frozen: qsTr("External frame frozen"),
            outside: qsTr("No external video")
        }
        const present = segments.map((segment) => segment.kind)
        return Object.keys(names)
            .filter((kind) => present.indexOf(kind) >= 0)
            .map((kind) => ({ name: names[kind], kind: kind }))
    }

    function colorOf(kind) {
        return { verified: Theme.success, estimated: Theme.textMuted, frozen: Theme.danger }[kind] || Theme.borderStrong
    }

    function opacityOf(kind) {
        return { verified: 1, estimated: 1, frozen: 0.85 }[kind] || 1
    }

    spacing: 6

    RowLayout {
        width: root.width
        spacing: Theme.sp3

        Text {
            text: qsTr("Sync confidence")
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }
        Text {
            Layout.fillWidth: true
            text: root.summary
            elide: Text.ElideRight
            color: Theme.textSecondary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.features: { "tnum": 1 }
        }
        Row {
            visible: root.width >= 760
            spacing: Theme.sp3
            Repeater {
                model: root.legend
                delegate: Row {
                    required property var modelData
                    spacing: 6
                    Rectangle {
                        width: 8; height: 8; radius: 2
                        anchors.verticalCenter: parent.verticalCenter
                        color: root.colorOf(modelData.kind)
                        opacity: root.opacityOf(modelData.kind)
                    }
                    Text {
                        text: modelData.name
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsCaption
                    }
                }
            }
        }
        Button {
            text: qsTr("Next to check")
            variant: "secondary"
            size: "sm"
            enabled: root.canReview
            onClicked: root.nextRequested()
        }
    }

    Item {
        id: track
        width: root.width
        height: 14

        Rectangle {
            y: 2
            width: parent.width
            height: 10
            radius: Theme.rSm
            color: Theme.bgSubtle
        }

        Repeater {
            model: root.segments
            delegate: Rectangle {
                required property var modelData
                readonly property real scale_: root.duration > 0 ? track.width / root.duration : 0
                x: modelData.start * scale_
                y: 2
                // A short verified span must stay visible on a long recording.
                width: Math.max(2, (modelData.end - modelData.start) * scale_)
                height: 10
                radius: 2
                color: root.colorOf(modelData.kind)
                opacity: root.opacityOf(modelData.kind)
            }
        }

        Rectangle {
            visible: root.duration > 0
            x: Math.max(0, Math.min(track.width - width, root.position / root.duration * track.width - 1))
            width: 2
            height: track.height
            radius: 1
            color: Theme.primary
        }

        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.PointingHandCursor
            preventStealing: true

            function seekAt(mx) {
                if (track.width > 0 && root.duration > 0)
                    root.seekRequested(Math.max(0, Math.min(1, mx / track.width)) * root.duration)
            }
            onPressed: (mouse) => seekAt(mouse.x)
            onPositionChanged: (mouse) => { if (pressed) seekAt(mouse.x) }
        }
    }
}
