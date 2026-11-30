import QtQuick
import QtQuick.Layouts
import Theme
import components

// Gallery section: media components (video stage, transport, scrub bar, play/pause, timeline).
Column {
    id: section
    width: parent ? parent.width : 1200
    spacing: Theme.sp4

    // Demo clip: 120 s at 150 fps. Playback and the timeline share `demoPos` (0..1).
    readonly property real demoDuration: 120
    readonly property int demoFps: 150
    readonly property var speedRates: [0.5, 1, 2]
    property real demoPos: 0.3
    property bool demoPlaying: false
    property int demoSpeedIndex: 1
    property real gazeT: 0
    property real inPos: -1
    property real outPos: -1

    function clamp01(v) { return Math.max(0, Math.min(1, v)) }

    function fmtTime(sec) {
        const m = Math.floor(sec / 60)
        const s = sec - m * 60
        return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s.toFixed(2)
    }

    function frameAt(pos) { return Math.floor(pos * demoDuration * demoFps) }

    component SubHead: Text {
        color: Theme.textSecondary
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsLabel
        font.weight: Font.DemiBold
    }

    component Hint: Text {
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
    }

    readonly property var demoLanes: [
        { name: qsTr("Fixation"), color: String(Theme.dataFixation),
          blocks: [[1.2, 4.6], [6.1, 9.3], [12.8, 17.0], [25.4, 28.1]] },
        { name: qsTr("Saccade"), color: String(Theme.dataSaccade),
          blocks: [[3.0, 3.5], [9.5, 10.1], [17.6, 18.4], [30.2, 30.9], [41.0, 41.8]] },
        { name: qsTr("Blink"), color: String(Theme.dataBlink),
          blocks: [[20.2, 20.6], [55.9, 56.4], [98.3, 98.7]] },
        { name: qsTr("AOI · Poster"), color: String(Theme.data1),
          blocks: [[4.0, 12.2], [30.0, 48.5], [70.0, 79.4], [104.0, 113.0]] },
        { name: qsTr("AOI · Screen"), color: String(Theme.data2),
          blocks: [[18.6, 25.0], [52.0, 58.6], [85.0, 93.0], [108.0, 114.4]] }
    ]

    // Playback clock (C3 demo): advances `demoPos` from wall-clock time at ~30 Hz.
    property real lastTickMs: 0
    Timer {
        id: playTimer
        interval: 33
        repeat: true
        running: section.demoPlaying && section.visible
        onRunningChanged: if (running) section.lastTickMs = Date.now()
        onTriggered: {
            const now = Date.now()
            const dt = (now - section.lastTickMs) / 1000
            section.lastTickMs = now
            const rate = section.speedRates[section.demoSpeedIndex]
            let p = section.demoPos + dt * rate / section.demoDuration
            if (p >= 1) {
                p = 1
                section.demoPlaying = false
            }
            section.demoPos = p
        }
    }

    // Gaze sampling demo (C8): ~30 Hz samples moving on a small circle.
    Timer {
        interval: 33
        repeat: true
        running: section.visible
        onTriggered: section.gazeT += 0.033 * 1.2
    }

    SubHead { text: qsTr("Video stage") }
    VideoStage {
        width: 640
        height: 360
        // No bundled sample frame: the stage shows its empty canvas with the overlay.
        source: ""
        overlayLabel: qsTr("Fixation · AOI Poster")
        overlaySwatch: Theme.dataFixation
        overlayMeta: qsTr("Frame 1204 / 18,000")
        gazeVisible: true
        fixation: true
        gazeX: 0.5 + 0.18 * Math.cos(section.gazeT)
        gazeY: 0.5 + 0.14 * Math.sin(section.gazeT)
    }
    Hint { text: qsTr("Stage · overlay label (event + AOI) · overlay meta (frame counter) · gaze ring in fixation colour (C8 demo)") }

    SubHead { text: qsTr("Transport · playing demo (C3 playback clock, C4 step, C7 speed)") }
    Transport {
        width: section.width
        playing: section.demoPlaying
        position: section.demoPos
        currentTimeText: section.fmtTime(section.demoPos * section.demoDuration)
        endTimeText: section.fmtTime(section.demoDuration)
        frameText: qsTr("Frame %1").arg(section.frameAt(section.demoPos))
        speedIndex: section.demoSpeedIndex
        showInOut: true
        showSkip: true
        onPlayToggled: section.demoPlaying = !section.demoPlaying
        onSeekRequested: (pos) => section.demoPos = section.clamp01(pos)
        onStepRequested: (delta) => {
            section.demoPlaying = false
            section.demoPos = section.clamp01(section.demoPos + delta / (section.demoDuration * section.demoFps))
        }
        onSkipRequested: (direction) => section.demoPos = section.clamp01(section.demoPos + direction * 5 / section.demoDuration)
        onSpeedChanged: (index) => section.demoSpeedIndex = index
        onMarkInRequested: section.inPos = section.demoPos
        onMarkOutRequested: section.outPos = section.demoPos
    }
    Hint {
        text: section.inPos >= 0 || section.outPos >= 0
              ? qsTr("In %1 · Out %2").arg(section.inPos >= 0 ? section.fmtTime(section.inPos * section.demoDuration) : "–")
                                     .arg(section.outPos >= 0 ? section.fmtTime(section.outPos * section.demoDuration) : "–")
              : qsTr("Space toggles play; Left / Right step one frame when the row has focus")
    }

    SubHead { text: qsTr("Transport · paused, default") }
    Transport {
        width: section.width
        playing: false
        position: 0.35
        currentTimeText: "00:42.00"
        endTimeText: "02:00.00"
        frameText: qsTr("Frame 6300")
        speedIndex: 1
    }

    SubHead { text: qsTr("Scrub bar states") }
    RowLayout {
        width: section.width
        spacing: Theme.sp3
        Text {
            text: "00:40.13"
            color: Theme.textPrimary
            font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
        ScrubBar {
            Layout.fillWidth: true
            value: 0.35
            onSeekRequested: (pos) => value = pos
        }
        Text {
            text: "02:00.00"
            color: Theme.textMuted
            font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
    }
    Hint { text: qsTr("Default: 4 px track, 12 px knob") }
    RowLayout {
        width: section.width
        spacing: Theme.sp3
        Text {
            text: "00:40.13"
            color: Theme.textPrimary
            font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
        ScrubBar {
            Layout.fillWidth: true
            value: 0.35
            forceHover: true
            onSeekRequested: (pos) => value = pos
        }
        Text {
            text: "02:00.00"
            color: Theme.textMuted
            font.family: Theme.fontFamily; font.pixelSize: Theme.fsCaption; font.weight: Font.DemiBold
            font.features: { "tnum": 1 }
        }
    }
    Hint { text: qsTr("Hover (forced): 6 px track, 16 px knob (C2)") }

    SubHead { text: qsTr("Play / pause icon (C1)") }
    RowLayout {
        spacing: Theme.sp4
        Repeater {
            model: [
                { label: qsTr("Play"), playing: false },
                { label: qsTr("Pause"), playing: true }
            ]
            delegate: Column {
                required property var modelData
                spacing: Theme.sp1
                PlayPauseIcon {
                    size: 24
                    color: Theme.textPrimary
                    playing: modelData.playing
                }
                Hint { text: modelData.label }
            }
        }
        Column {
            spacing: Theme.sp1
            Rectangle {
                id: toggleBtn
                property bool isPlaying: false
                width: 36; height: 36; radius: 18
                color: toggleArea.containsMouse ? Theme.primaryHover : Theme.primary
                PlayPauseIcon {
                    anchors.centerIn: parent
                    size: 16
                    color: Theme.textOnPrimary
                    playing: toggleBtn.isPlaying
                }
                MouseArea {
                    id: toggleArea
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: toggleBtn.isPlaying = !toggleBtn.isPlaying
                }
            }
            Hint { text: qsTr("Toggle") }
        }
    }

    SubHead { text: qsTr("Timeline · lanes, ruler, playhead bound to transport position") }
    Timeline {
        width: section.width
        lanes: section.demoLanes
        duration: section.demoDuration
        viewStart: 0
        viewEnd: section.demoDuration
        position: section.demoPos * section.demoDuration
        onSeekRequested: (seconds) => {
            section.demoPlaying = false
            section.demoPos = section.clamp01(seconds / section.demoDuration)
        }
    }
    Hint { text: qsTr("Click or drag the lanes to seek; zoom buttons scale around the playhead (instant)") }
}
