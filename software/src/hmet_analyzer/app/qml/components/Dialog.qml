import QtQuick
import QtQuick.Controls.Basic
import Theme

// Modal dialog (E5): backdrop rgba(15,23,42,.35) fades in; the dialog grows to full size and fades (page).
//   Dialog { id: del; title: "Delete 3 recordings?"; dialogWidth: 640
//            Text { text: "This cannot be undone." }                 // body slot
//            footerContent: [ Button {...}, Button {...} ]           // footer slot (buttons)
//            onAccepted: ...; onRejected: ... }
//   del.open(); del.accept(); del.close()  (close() without accept emits rejected)
// Esc closes (rejected). Clicks outside do not close.
// Growing from the trigger (audit item M5): del.openFrom(button) opens the dialog so that it grows
// from 0.9 around the centre of `button`; a cancel shrinks it back towards that point, a confirm
// only fades (the action goes ahead). For a dialog the view model opens a moment after a click,
// call del.setOrigin(control) on the click: the origin counts if the dialog opens within 1 s.
// No origin, a hidden or gone control or an expired origin: it grows from the centre (0.96).
// Reduced motion: no scaling, fades only.
Popup {
    id: root

    property string title: ""
    property int dialogWidth: 640
    // Body content (default slot).
    default property alias content: bodyCol.data
    // Footer buttons (footer slot).
    property alias footerContent: footerRow.data

    signal accepted()
    signal rejected()

    property bool _accepting: false

    // Trigger control for the next open (see openFrom / setOrigin); cleared after every close.
    property Item originItem: null
    // false: a close never shrinks back (for a dialog the view model also closes after success).
    property bool returnToOrigin: true
    property real _originStamp: 0
    property bool _hasOrigin: false
    // Origin in the panel's own coordinates (the scale origin).
    property real _ox: panel.width / 2
    property real _oy: panel.height / 2
    readonly property real _enterScale: Theme.reduceMotion ? 1 : (_hasOrigin ? 0.9 : 0.96)
    readonly property real _exitScale: (_hasOrigin && returnToOrigin && !_accepting && !Theme.reduceMotion) ? 0.9 : 1

    function openFrom(item) {
        setOrigin(item)
        open()
    }

    function setOrigin(item) {
        originItem = item
        _originStamp = Date.now()
    }

    // Read the trigger's centre once, as the dialog opens.
    function _takeOrigin() {
        const it = originItem
        _hasOrigin = false
        if (it && it.visible && Date.now() - _originStamp <= 1000
                && it.Window.window && it.Window.window === canvas.Window.window) {
            const p = it.mapToItem(panel, it.width / 2, it.height / 2)
            _ox = p.x
            _oy = p.y
            _hasOrigin = true
        } else {
            _ox = Qt.binding(function() { return panel.width / 2 })
            _oy = Qt.binding(function() { return panel.height / 2 })
        }
        originItem = null
    }

    // Confirm: emits accepted() and closes. Any other close (Esc, close()) emits rejected().
    function accept() {
        _accepting = true
        accepted()
        close()
    }

    parent: Overlay.overlay
    x: 0
    y: 0
    width: parent ? parent.width : 0
    height: parent ? parent.height : 0
    modal: true
    dim: false
    focus: true
    padding: 0
    closePolicy: Popup.CloseOnEscape
    background: Item {}

    // Focus (M8): every open starts on the panel, never on a button that had focus last time
    // (the popup remembers its focused child, so Enter right after a reopen confirmed a delete).
    // Tab then starts from the first control; closing hands focus back to the opener (Qt).
    // Interruption (M9): an open after a finished close starts from the start values; an open
    // while the close still runs keeps the same origin and grows back from the current frame.
    // The enter and exit animations therefore have no fixed `from`.
    property bool _closedFully: true
    onAboutToShow: {
        if (_closedFully) {
            _takeOrigin()
            scrim.opacity = 0
            panel.opacity = 0
            grow.xScale = _enterScale
            grow.yScale = _enterScale
        } else {
            originItem = null
        }
        _closedFully = false
        panel.focus = true
    }
    onOpened: {
        _accepting = false
        panel.forceActiveFocus()
    }
    onClosed: {
        _closedFully = true
        if (!_accepting) rejected()
        _accepting = false
        _hasOrigin = false
        originItem = null
    }

    // E5 open: backdrop fades, dialog grows to 1 (from 0.9 around its trigger, else 0.96) and fades (page)
    enter: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: scrim; property: "opacity"; to: 1
                duration: Theme.fade(Theme.motion.page); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; to: 1
                duration: Theme.fade(Theme.motion.page); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
            NumberAnimation {
                target: grow; properties: "xScale,yScale"; to: 1
                duration: Theme.move(Theme.motion.page); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.decelerate
            }
        }
    }
    exit: Transition {
        ParallelAnimation {
            NumberAnimation {
                target: scrim; property: "opacity"; to: 0
                duration: Theme.fade(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            NumberAnimation {
                target: panel; property: "opacity"; to: 0
                duration: Theme.fade(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
            // A cancel shrinks back towards the trigger; a confirm keeps the size.
            NumberAnimation {
                target: grow; properties: "xScale,yScale"; to: root._exitScale
                duration: Theme.move(Theme.motion.fast); easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
            }
        }
    }

    contentItem: Item {
        id: canvas

        Rectangle {
            id: scrim
            anchors.fill: parent
            color: Qt.rgba(0.0588, 0.0902, 0.1647, 0.35)
        }

        Rectangle {
            id: panel
            anchors.centerIn: parent
            width: root.dialogWidth
            height: col.height
            radius: Theme.rLg
            color: Theme.bgSurface
            clip: true
            transform: Scale { id: grow; origin.x: root._ox; origin.y: root._oy }

            Column {
                id: col
                width: parent.width

                Item {
                    width: col.width
                    height: 56
                    Text {
                        x: 24
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 48
                        text: root.title
                        elide: Text.ElideRight
                        font.family: Theme.fontDisplay
                        font.pixelSize: Theme.fsCardTitle
                        font.weight: Theme.weightSemibold
                        color: Theme.textPrimary
                    }
                }

                Item {
                    width: col.width
                    height: bodyCol.height > 0 ? bodyCol.height + 40 : 0
                    Column {
                        id: bodyCol
                        x: 24
                        y: 20
                        width: col.width - 48
                        spacing: Theme.sp3
                    }
                }

                Item {
                    width: col.width
                    height: 58
                    Rectangle {
                        // clip does not follow the panel's rounded corners
                        anchors.fill: parent
                        color: Theme.bgCanvas
                        bottomLeftRadius: Theme.rLg
                        bottomRightRadius: Theme.rLg
                    }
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
                        anchors.rightMargin: 24
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.sp2
                    }
                }
            }
        }
    }
}
