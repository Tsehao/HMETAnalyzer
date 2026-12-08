import QtQuick
import QtQuick.Controls.Basic
import Theme

// Right side panel, 440 px, over the content (E4). The content behind does not move.
//   Drawer { id: settings; title: "Run settings"
//            Text { text: "body" }                      // body slot (scrolls)
//            footerContent: [ Button {...}, Button {...} ] }   // footer slot
//   settings.open(); settings.close(); settings.opened
// Built on a non-modal Popup parented to the window overlay; Esc closes.
// Title from a row (audit item M6): drawer.titleFrom(table, table.rowTextRect(row)) just before the
// drawer opens (it counts for 1 s) or while it is open. The title text then moves from that row
// into the header (motion.trail, expand) and grows from table-cell to title size; the panel does
// not slide, its background fades in fast and the rest fades in after half the move. Open already:
// the move replays and the body fades again. A null rect (row out of view), no call or reduced
// motion: the usual slide in.
Popup {
    id: root

    property string title: ""
    property int drawerWidth: 440
    // E4 default: a 24 px nudge plus fade. A wide panel can slide in from the window edge
    // instead (slideDistance: drawerWidth, slideDuration: Theme.motion.emphasis, fadeFrom: 1).
    property real slideDistance: 24
    property int slideDuration: Theme.motion.page
    property real fadeFrom: 0
    // Reduced motion: no slide, and always a short fade (even for fadeFrom: 1 panels).
    readonly property real _slideDistance: Theme.reduceMotion ? 0 : slideDistance
    readonly property real _fadeFrom: Theme.reduceMotion ? 0 : fadeFrom
    // Body content (default slot, scrolls).
    default property alias content: bodyCol.data
    // Footer buttons (footer slot).
    property alias footerContent: footerRow.data

    property var _titleOrigin: null
    property real _titleOriginStamp: 0
    // True while the open uses a row origin (no slide; the title moves instead).
    property bool _fromRow: false
    readonly property real _titleStartScale: Theme.fsTableCell / Theme.fsSection

    function titleFrom(item, rect) {
        if (!item || !rect || Theme.reduceMotion) {
            _titleOrigin = null
            return
        }
        if (root.opened) {
            if (_measureTitleStart(item, rect)) {
                retitleAnim.restart()
            }
            return
        }
        _titleOrigin = { item: item, rect: rect }
        _titleOriginStamp = Date.now()
    }

    // Record where the row text sits (scene coordinates). The offset to the title's place at
    // rest is measured again on every frame of the move, from where the popup really is (it can
    // still be placed after this runs).
    function _measureTitleStart(item, rect) {
        if (!item.visible || !root.parent || !item.Window.window || item.Window.window !== root.parent.Window.window)
            return false
        const from = item.mapToItem(null, rect.x, rect.y + rect.height / 2)
        panel.fromX = from.x
        panel.fromY = from.y
        panel.flyT = 1
        return true
    }

    // Interruption (M9): an open after a finished close sets the start values here; an open
    // while the close still runs slides back from where the panel is (never from a row), so
    // the enter and exit animations have no fixed `from`.
    property bool _closedFully: true
    onAboutToShow: {
        const o = _titleOrigin
        _titleOrigin = null
        _fromRow = _closedFully && !!o && !Theme.reduceMotion && Date.now() - _titleOriginStamp <= 1000
                   && _measureTitleStart(o.item, o.rect)
        panel.focus = true
        if (!_fromRow)
            panel.flyT = 0
        if (_closedFully) {
            panel.slide = _fromRow ? 0 : _slideDistance
            panel.opacity = _fromRow ? 1 : _fadeFrom
            panel.surfaceOpacity = _fromRow ? 0 : 1
        }
        _closedFully = false
    }
    onClosed: {
        _closedFully = true
        retitleAnim.stop()
    }
    // Focus (M8): every open starts on the panel, never on a control that had focus last time
    // (Enter on a remembered Delete recording button). Closing hands focus back to the opener (Qt).
    onOpened: panel.forceActiveFocus()

    parent: Overlay.overlay
    // The popup itself is the 440 px panel at the right edge, so the content
    // behind stays clickable; the E4 slide is a Translate on the content item.
    x: parent ? parent.width - drawerWidth : 0
    y: 0
    width: drawerWidth
    height: parent ? parent.height : 0
    modal: false
    dim: false
    focus: true
    padding: 0
    closePolicy: Popup.CloseOnEscape
    background: Item {}

    // E4 open: slide from right 24 px + fade (page, decelerate). From a row (M6): no slide; the
    // title moves from the row, the background fades in fast, the rest after half the move.
    enter: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: panel; property: "slide"; to: 0
                duration: Theme.move(root.slideDuration); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; to: 1
                duration: Theme.fade(Theme.motion.page); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "surfaceOpacity"; to: 1
                duration: Theme.fade(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "flyT"; to: 0
                duration: Theme.move(Theme.motion.trail); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.expand
            }
            SequentialAnimation {
                PropertyAction { target: panel; properties: "chromeOpacity,bodyOpacity"; value: root._fromRow ? 0 : 1 }
                PauseAnimation { duration: root._fromRow ? Theme.move(Theme.motion.trail) / 2 : 0 }
                NumberAnimation {
                    target: panel; properties: "chromeOpacity,bodyOpacity"; to: 1
                    duration: root._fromRow ? Theme.fade(160) : 0
                    easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
                }
            }
        }
    }

    // Another row while open: the title moves again from that row and the body fades in again.
    ParallelAnimation {
        id: retitleAnim
        NumberAnimation {
            target: panel; property: "flyT"; to: 0
            duration: Theme.move(Theme.motion.trail); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.expand
        }
        SequentialAnimation {
            PropertyAction { target: panel; property: "bodyOpacity"; value: 0 }
            PauseAnimation { duration: Theme.move(Theme.motion.trail) / 2 }
            NumberAnimation {
                target: panel; property: "bodyOpacity"; to: 1
                duration: Theme.fade(160); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
        }
    }
    // E4 close: accelerate, fast
    exit: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: panel; property: "slide"; to: root._slideDistance
                duration: Theme.move(root.slideDistance > 24 ? Theme.motion.base : Theme.motion.fast)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; to: root._fadeFrom
                duration: Theme.fade(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
        }
    }

    contentItem: Item {
        id: panel
        property real slide: root.slideDistance
        // M6: title offset and size while it moves in from a row; layer opacities around it.
        // flyT: 1 = title at the row, 0 = at rest. fromX / fromY: the row text in scene
        // coordinates. _rest: the title's left middle at rest, re-read whenever flyT changes.
        property real flyT: 0
        property real fromX: 0
        property real fromY: 0
        readonly property point _rest: {
            flyT; root.x; root.y; slide
            return head.mapToItem(null, titleText.x, titleText.y + titleText.height / 2)
        }
        readonly property real titleDx: flyT === 0 ? 0 : (fromX - _rest.x) * flyT
        readonly property real titleDy: flyT === 0 ? 0 : (fromY - _rest.y) * flyT
        readonly property real titleScale: 1 - (1 - root._titleStartScale) * flyT
        property real surfaceOpacity: 1
        property real chromeOpacity: 1
        property real bodyOpacity: 1
        transform: Translate { x: panel.slide }

        // Soft shadow to the left (Theme.shadowDialog colour), a 16 px horizontal fade.
        Rectangle {
            x: -16
            width: 16
            height: parent.height
            opacity: panel.surfaceOpacity
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0.0; color: "transparent" }
                GradientStop { position: 1.0; color: Theme.shadowDialog.color }
            }
        }

        Rectangle {
            id: surface
            anchors.fill: parent
            opacity: panel.surfaceOpacity
            color: Theme.bgSurface
            border.width: 1
            border.color: Theme.borderDefault
        }

        Item {
            id: head
            anchors.left: surface.left
            anchors.right: surface.right
            anchors.top: surface.top
            height: 56

            Text {
                id: titleText
                transform: [
                    Scale { origin.x: 0; origin.y: titleText.height / 2; xScale: panel.titleScale; yScale: panel.titleScale },
                    Translate { x: panel.titleDx; y: panel.titleDy }
                ]
                anchors.left: parent.left
                anchors.leftMargin: 16
                anchors.right: closeBtn.left
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                text: root.title
                elide: Text.ElideRight
                font.family: Theme.fontDisplay
                font.pixelSize: Theme.fsSection
                font.weight: Theme.weightSemibold
                color: Theme.textPrimary
            }
            IconButton {
                id: closeBtn
                opacity: panel.chromeOpacity
                anchors.right: parent.right
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                icon: "x"
                tooltip: qsTr("Close")
                onClicked: root.close()
            }
            Rectangle {
                opacity: panel.chromeOpacity
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.borderDefault
            }
        }

        Flickable {
            id: flick
            opacity: panel.bodyOpacity
            anchors.left: surface.left
            anchors.right: surface.right
            anchors.top: head.bottom
            anchors.bottom: foot.top
            contentWidth: width
            contentHeight: bodyCol.height + 32
            clip: true
            boundsBehavior: Flickable.StopAtBounds

            Column {
                id: bodyCol
                x: 16
                y: 16
                width: flick.width - 32
                spacing: Theme.sp4
            }
        }

        Item {
            id: foot
            opacity: panel.bodyOpacity
            anchors.left: surface.left
            anchors.right: surface.right
            anchors.bottom: surface.bottom
            height: footerRow.height > 0 ? 56 : 0
            visible: height > 0

            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.top: parent.top
                height: 1
                color: Theme.borderDefault
            }
            Row {
                id: footerRow
                anchors.right: parent.right
                anchors.rightMargin: 16
                anchors.verticalCenter: parent.verticalCenter
                spacing: Theme.sp2
            }
        }
    }
}
