import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Effects
import Theme

// Popover: generic floating surface (Basic Popup restyled, sheet .pop).
// Declare it inside the trigger, or set `parent` to the trigger item. `align` picks the trigger
// edge it lines up with ("left" | "right"); `gap` is the distance below the trigger.
// When the window has no room below but has room above, it opens above the trigger
// instead (triggers at the bottom of a side panel), and grows upwards from there.
// Children go into `content` (default property).
// B6: open = fade + scale 0.98 -> 1 from the anchor side (base, standard); close = 120 ms (fast, accelerate).
Popup {
    id: root

    property string align: "left"
    property real gap: 4
    readonly property bool openUp: _roomBelow < implicitHeight + gap + 8 && _roomAbove > _roomBelow
    default property alias content: body.data

    padding: Theme.sp1
    // A list wider than its trigger stays inside the window sideways.
    leftMargin: 6
    rightMargin: 6
    modal: false
    focus: false
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
    transformOrigin: openUp ? (align === "right" ? Popup.BottomRight : Popup.Bottom)
                            : (align === "right" ? Popup.TopRight : Popup.Top)
    x: parent ? (align === "right" ? parent.width - width : 0) : 0
    y: parent ? (openUp ? -height - gap : parent.height + gap) : 0

    // Room above and below the trigger, measured when it opens. openUp follows the
    // list's height, which is only known once its rows are laid out.
    property real _roomAbove: 0
    property real _roomBelow: Infinity
    // Interruption (M9): an open after a finished close starts at opacity 0 and scale 0.98; an
    // open while the close still runs continues from the current frame (no fixed `from`).
    property bool _closedFully: true
    onClosed: _closedFully = true
    onAboutToShow: {
        if (_closedFully) {
            opacity = 0
            scale = Theme.reduceMotion ? 1 : 0.98
        }
        _closedFully = false
        // The overlay spans the scene; Window.* is empty inside a QQuickWidget.
        const scene = parent ? parent.Overlay.overlay : null
        if (!scene) {
            _roomAbove = 0
            _roomBelow = Infinity
            return
        }
        _roomAbove = parent.mapToItem(scene, 0, 0).y
        _roomBelow = scene.height - (_roomAbove + parent.height)
    }

    background: Rectangle {
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        radius: Theme.rMd
        layer.enabled: true
        layer.effect: MultiEffect {
            shadowEnabled: true
            shadowColor: Theme.shadowPopover.color
            shadowVerticalOffset: Theme.shadowPopover.y
            shadowBlur: 0.5
        }
    }

    // B6 open
    enter: Transition {
        ParallelAnimation {
            NumberAnimation {
                property: "opacity"; to: 1
                duration: Theme.fade(Theme.motion.base)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
            NumberAnimation {
                property: "scale"; to: 1
                duration: Theme.move(Theme.motion.base)
                easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
            }
        }
    }

    // B6 close (120 ms, accelerate)
    exit: Transition {
        NumberAnimation {
            property: "opacity"; to: 0
            duration: Theme.fade(Theme.motion.fast)
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.accelerate
        }
    }

    contentItem: Item {
        id: body
        implicitWidth: childrenRect.width
        implicitHeight: childrenRect.height
    }
}
