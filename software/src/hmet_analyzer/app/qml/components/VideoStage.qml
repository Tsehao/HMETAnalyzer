import QtQuick
import Theme

// Dark video stage (Theme.stageBg, radius rMd, clipped). Hosts a frame image,
// an overlay label pill (top-left), an overlay meta pill (top-right) and the gaze marker.
// Gaze coordinates are normalised 0..1 in video space and mapped into the
// letterboxed frame rectangle (`contentRect`).
// Custom frame content (Q4) goes into `content`; it is placed over `contentRect`.
Rectangle {
    id: root

    property url source: ""
    property string overlayLabel: ""
    property color overlaySwatch: Theme.dataSaccade
    property string overlayMeta: ""

    property bool gazeVisible: false
    property real gazeX: 0.5          // 0..1 in video coordinates
    property real gazeY: 0.5
    property color gazeColor: "#3FBF9B"   // light tone of Theme.dataFixation, readable on video
    property bool fixation: false     // ring fill in Theme.dataFixation at 25 %

    // Loading cue (white orbit on a dim scrim) while the video or its data source loads.
    property bool loading: false
    property string loadingText: ""

    // Frame size in video pixels. Defaults to the source image once loaded.
    property size frameSize: image.status === Image.Ready && image.sourceSize.width > 0
                             ? Qt.size(image.sourceSize.width, image.sourceSize.height)
                             : Qt.size(16, 9)

    // Letterboxed rectangle that the frame occupies inside the stage.
    readonly property rect contentRect: {
        const fw = frameSize.width
        const fh = frameSize.height
        if (width <= 0 || height <= 0 || fw <= 0 || fh <= 0)
            return Qt.rect(0, 0, width, height)
        const s = Math.min(width / fw, height / fh)
        const w = fw * s
        const h = fh * s
        return Qt.rect((width - w) / 2, (height - h) / 2, w, h)
    }

    // Custom frame content: placed over contentRect.
    property alias content: frameSlot.data

    implicitWidth: 640
    implicitHeight: 360
    color: Theme.stageBg
    radius: Theme.rMd
    clip: true

    Image {
        id: image
        anchors.fill: parent
        source: root.source
        visible: root.source.toString() !== ""
        fillMode: Image.PreserveAspectFit
        asynchronous: true
        smooth: true
        cache: true
    }

    Item {
        id: frameSlot
        x: root.contentRect.x
        y: root.contentRect.y
        width: root.contentRect.width
        height: root.contentRect.height
    }

    // Overlay label (event / AOI): 26 px pill, rgba(11,15,20,.6), white caption 600.
    Rectangle {
        id: labelPill
        visible: root.overlayLabel !== ""
        x: 12
        y: 12
        height: 26
        radius: height / 2
        width: labelRow.width + 20
        color: Qt.rgba(11 / 255, 15 / 255, 20 / 255, 0.6)

        Row {
            id: labelRow
            x: 10
            anchors.verticalCenter: parent.verticalCenter
            spacing: 6
            Rectangle {
                width: 8; height: 8; radius: height / 2
                anchors.verticalCenter: parent.verticalCenter
                color: root.overlaySwatch
            }
            Text {
                text: root.overlayLabel
                color: "#FFFFFF"
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.weight: Font.DemiBold
            }
        }
    }

    // Overlay meta (frame counter): 26 px pill, top-right.
    Rectangle {
        id: metaPill
        visible: root.overlayMeta !== ""
        anchors.right: parent.right
        anchors.rightMargin: 12
        y: 12
        height: 26
        radius: height / 2
        width: metaText.implicitWidth + 20
        color: Qt.rgba(11 / 255, 15 / 255, 20 / 255, 0.6)

        Text {
            id: metaText
            anchors.centerIn: parent
            text: root.overlayMeta
            color: Qt.rgba(1, 1, 1, 0.85)
            font.family: Theme.fontMono
            font.pixelSize: 11
            font.weight: Theme.weightSemibold
            font.features: { "tnum": 1 }
        }
    }

    // Gaze marker: 22 px ring, 2 px white stroke, 1 px dark outline, 4 px centre dot.
    Item {
        id: gaze
        width: 24
        height: 24
        opacity: root.gazeVisible ? 1 : 0
        visible: opacity > 0
        x: root.contentRect.x + root.gazeX * root.contentRect.width - width / 2
        y: root.contentRect.y + root.gazeY * root.contentRect.height - height / 2

        // C8: position smoothed between samples by at most one frame (16 ms, linear).
        Behavior on x { NumberAnimation { duration: 16; easing.type: Easing.Linear } }
        Behavior on y { NumberAnimation { duration: 16; easing.type: Easing.Linear } }

        Rectangle {
            anchors.fill: parent
            radius: Theme.rLg
            color: "transparent"
            border.width: 1
            border.color: Qt.rgba(0, 0, 0, 0.55)
        }

        Rectangle {
            anchors.centerIn: parent
            width: 22
            height: 22
            radius: height / 2
            color: root.fixation
                   ? Qt.rgba(Theme.dataFixation.r, Theme.dataFixation.g, Theme.dataFixation.b, 0.25)
                   : "transparent"
            border.width: 2
            border.color: root.gazeColor
        }

        Rectangle {
            anchors.centerIn: parent
            width: 4
            height: 4
            radius: 2
            color: root.gazeColor
        }
    }

    VideoLoadingOverlay {
        active: root.loading
        text: root.loadingText
    }
}
