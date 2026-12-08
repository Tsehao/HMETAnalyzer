import QtQuick
import QtQuick.Layouts
import HmetItems
import Theme

// Timeline (mockup .timeline): header with zoom, time ruler, lanes and playhead.
// All times are seconds. The playhead x is bound directly to `position` (C3):
// the playback clock interpolates, so there is no Behavior here.
// Zoom is instant (C5 animated zoom is P2).
Column {
    id: root

    property var lanes: []                  // [{name, color, blocks: [[start, end], ...]}]
    // Preferred for long recordings: a LaneSet (viewmodels/timeline_model.py) read
    // directly in Python, so a rebuild does not convert thousands of blocks via QML.
    property QtObject laneSet: null
    property real duration: 0               // seconds
    property real position: 0               // playhead, seconds
    property real viewStart: 0              // seconds
    property real viewEnd: duration         // seconds
    property string title: qsTr("Timeline")
    property var legend: []                 // optional [{name, color}]
    property string legendTitle: ""         // optional lead-in before the legend, e.g. "Mapping confidence"
    property int nameWidth: 72              // must match the lane name column of TimelineLanes
    property int laneHeight: 18             // row height per lane track
    property real defaultSpan: 0            // seconds; > 0 opens a window that follows the playhead
    property bool followPlayhead: true      // keep playhead centered while window scrolls continuously
    property bool _pointerScrubbing: false

    readonly property real span: Math.max(0.001, viewEnd - viewStart)
    readonly property real trackWidth: Math.max(0, lanesItem.width - root.nameWidth)
    readonly property var tickSteps: [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800]
    readonly property real tickStep: {
        const target = span / 6
        for (let i = 0; i < tickSteps.length; ++i) {
            if (tickSteps[i] >= target)
                return tickSteps[i]
        }
        return tickSteps[tickSteps.length - 1]
    }
    readonly property var ticks: {
        const out = []
        const first = Math.ceil(viewStart / tickStep) * tickStep
        for (let t = first; t <= viewEnd + 1e-9 && out.length < 40; t += tickStep)
            out.push(t)
        return out
    }

    signal seekRequested(real seconds)

    function clampSeconds(s) { return Math.max(0, Math.min(duration, s)) }

    function xOf(seconds) { return root.nameWidth + (seconds - viewStart) / span * trackWidth }

    function formatTime(sec) {
        const total = Math.max(0, Math.round(sec))
        const m = Math.floor(total / 60)
        const s = total - m * 60
        return m + ":" + (s < 10 ? "0" : "") + s
    }

    // Zoom by `scale` (0.5 = zoom in, 2 = zoom out), keeping the playhead fixed
    // when it is in view, otherwise the centre of the view.
    function zoomAround(scale) {
        const total = Math.max(duration, 0.001)
        const minSpan = Math.min(total, 2)
        const newSpan = Math.min(total, Math.max(minSpan, span * scale))
        const anchor = (position >= viewStart && position <= viewEnd) ? position : viewStart + span / 2
        const frac = (anchor - viewStart) / span
        const start = Math.max(0, Math.min(anchor - frac * newSpan, total - newSpan))
        root.viewStart = start
        root.viewEnd = start + newSpan
    }

    function centerOnPosition() {
        if (duration <= 0)
            return
        if (defaultSpan <= 0 && span >= duration) {
            root.viewStart = 0
            root.viewEnd = duration
            return
        }
        const currentSpan = Math.min(duration, Math.max(0.001, span))
        if (currentSpan >= duration - 1e-6) {
            root.viewStart = 0
            root.viewEnd = duration
            return
        }
        const targetStart = Math.max(0, Math.min(position - currentSpan / 2, duration - currentSpan))
        if (Math.abs(targetStart - viewStart) > 1e-4 || Math.abs((targetStart + currentSpan) - viewEnd) > 1e-4) {
            root.viewStart = targetStart
            root.viewEnd = targetStart + currentSpan
        }
    }

    function resetDefaultView() {
        if (duration <= 0) {
            root.viewStart = 0
            root.viewEnd = 0
            return
        }
        if (defaultSpan <= 0) {
            root.viewStart = 0
            root.viewEnd = duration
            return
        }
        const w = Math.min(defaultSpan, duration)
        const start = Math.max(0, Math.min(position - w / 2, duration - w))
        root.viewStart = start
        root.viewEnd = start + w
    }

    onDurationChanged: resetDefaultView()
    onDefaultSpanChanged: resetDefaultView()
    Component.onCompleted: resetDefaultView()

    // Keep playhead centered while tracks glide continuously underneath.
    onPositionChanged: {
        if (root.followPlayhead && !root._pointerScrubbing && root.duration > 0 && root.span < root.duration)
            root.centerOnPosition()
    }

    spacing: 6
    width: 640 // consumers normally bind this to their container width

    RowLayout {
        id: head
        width: root.width
        spacing: Theme.sp2

        Text {
            text: root.title
            color: Theme.textPrimary
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsLabel
            font.weight: Font.DemiBold
        }

        Text {
            text: qsTr("Zoom %1×").arg(Math.max(1, Math.round(root.duration / root.span)))
            color: Theme.textMuted
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsCaption
            font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
            Layout.leftMargin: Theme.sp1
        }

        IconButton {
            icon: "zoom-out"
            bordered: true
            tooltip: qsTr("Zoom out")
            onClicked: root.zoomAround(2)
        }
        IconButton {
            icon: "zoom-in"
            bordered: true
            tooltip: qsTr("Zoom in")
            onClicked: root.zoomAround(0.5)
        }

        Item { Layout.fillWidth: true }

        Row {
            visible: root.legend.length > 0
            spacing: Theme.sp2
            Text {
                visible: root.legendTitle !== ""
                anchors.verticalCenter: parent.verticalCenter
                text: root.legendTitle
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.weight: Theme.weightSemibold
            }
            Repeater {
                model: root.legend
                delegate: Row {
                    required property var modelData
                    spacing: 4
                    Rectangle {
                        width: 8; height: 8; radius: height / 2
                        anchors.verticalCenter: parent.verticalCenter
                        color: modelData.color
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
    }

    // Ruler: tick labels from viewStart..viewEnd (11 px, muted), clipped cleanly to track region.
    Item {
        id: ruler
        width: root.width
        height: 14

        Item {
            x: Math.max(0, root.nameWidth - 16)
            width: Math.max(0, root.trackWidth + 32)
            height: parent.height
            clip: true

            Repeater {
                model: root.ticks
                delegate: Text {
                    required property var modelData
                    readonly property real padLeft: root.nameWidth - Math.max(0, root.nameWidth - 16)
                    x: padLeft + (modelData - root.viewStart) / root.span * root.trackWidth - width / 2
                    y: 0
                    text: root.formatTime(modelData)
                    color: Theme.textMuted
                    font.family: Theme.fontMono
                    font.pixelSize: 11
                    font.features: { "tnum": 1 }
                }
            }
        }
    }

    // Lanes + playhead + pointer seeking.
    Item {
        id: lanesArea
        width: root.width
        height: lanesItem.height

        TimelineLanes {
            id: lanesItem
            anchors.left: parent.left
            anchors.right: parent.right
            lanes: root.lanes
            laneSet: root.laneSet
            duration: root.duration
            viewStart: root.viewStart
            viewEnd: root.viewEnd
            laneHeight: root.laneHeight
            nameWidth: root.nameWidth
            trackColor: Theme.bgSubtle
            textColor: Theme.textSecondary
        }

        // C3 playhead: bound straight to position (no Behavior).
        Rectangle {
            id: playhead
            visible: root.position >= root.viewStart && root.position <= root.viewEnd
            x: root.xOf(root.position) - 1
            y: 0
            width: 2
            height: lanesItem.height
            radius: 1
            color: Theme.primary

            Rectangle {
                x: -4
                y: -2
                width: 10; height: 10; radius: height / 2
                color: Theme.primary
            }
        }

        MouseArea {
            anchors.fill: lanesItem
            cursorShape: Qt.PointingHandCursor
            preventStealing: true

            function seekAt(mx) {
                if (root.trackWidth <= 0)
                    return
                const frac = (mx - root.nameWidth) / root.trackWidth
                root.seekRequested(root.clampSeconds(root.viewStart + frac * root.span))
            }
            onPressed: (mouse) => {
                root._pointerScrubbing = true
                seekAt(mouse.x)
            }
            onPositionChanged: (mouse) => { if (pressed) seekAt(mouse.x) }
            onReleased: {
                root._pointerScrubbing = false
                if (root.followPlayhead)
                    root.centerOnPosition()
            }
            onCanceled: { root._pointerScrubbing = false }
            onWheel: (wheel) => {
                if (wheel.modifiers & Qt.ControlModifier) {
                    const dy = wheel.angleDelta.y
                    if (dy !== 0)
                        root.zoomAround(dy > 0 ? 0.8 : 1.25)
                    wheel.accepted = true
                    return
                }
                if (wheel.angleDelta.x !== 0 || (wheel.modifiers & Qt.ShiftModifier)) {
                    if (root.duration > 0 && root.span < root.duration) {
                        const rawDelta = wheel.angleDelta.x !== 0 ? -wheel.angleDelta.x : -wheel.angleDelta.y
                        const deltaSec = (rawDelta / 120.0) * root.span * 0.15
                        const start = Math.max(0, Math.min(root.viewStart + deltaSec, root.duration - root.span))
                        const w = root.span
                        root.viewStart = start
                        root.viewEnd = start + w
                    }
                    wheel.accepted = true
                    return
                }
                wheel.accepted = false
            }
        }
    }
}
