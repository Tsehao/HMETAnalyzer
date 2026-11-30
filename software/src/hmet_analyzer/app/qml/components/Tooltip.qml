import QtQuick
import Theme

// Tooltip: small dark label above (or automatically below when clipped at top) `target`.
// Declare it under the same parent as the target (or the target itself). Fades in with
// Theme.motion.fast; `shown` drives visibility.
Item {
    id: root

    property Item target: null
    property string text: ""
    property bool shown: false
    property bool preferBelow: false
    property Item clipBounds: null
    property Item fitBounds: null

    // Re-evaluated when the target moves: x/y/width are read so the binding tracks them.
    readonly property point anchorPoint: {
        if (!target || !parent)
            return Qt.point(0, 0)
        const tracked = target.x + target.y + target.width
        return target.mapToItem(parent, target.width / 2, 0)
    }

    readonly property bool placeBelow: {
        if (preferBelow)
            return true
        if (clipBounds && target) {
            const tracked = target.x + target.y + target.height + (parent ? parent.y : 0)
            const posInClip = target.mapToItem(clipBounds, 0, 0)
            return posInClip.y < height + 10
        }
        return false
    }

    readonly property real _naturalWidth: label.implicitWidth + 2 * 8
    readonly property real _fitLeft: fitBounds && parent ? fitBounds.mapToItem(parent, 2, 0).x : -1e6
    readonly property real _fitRight: fitBounds && parent ? fitBounds.mapToItem(parent, fitBounds.width - 2, 0).x : 1e6
    readonly property real _fitWidth: fitBounds ? Math.max(40, fitBounds.width - 4) : 1e6

    width: fitBounds ? Math.min(_naturalWidth, _fitWidth) : _naturalWidth
    height: label.implicitHeight + 2 * 6
    x: {
        const centered = anchorPoint.x - width / 2
        if (!fitBounds)
            return centered
        return Math.max(_fitLeft, Math.min(_fitRight - width, centered))
    }
    y: placeBelow
        ? (anchorPoint.y + (target ? target.height : 0) + 8)
        : (anchorPoint.y - height - 8)
    z: 1000
    opacity: shown && text !== "" ? 1 : 0
    visible: opacity > 0
    Behavior on opacity {
        NumberAnimation {
            duration: Theme.motion.fast
            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
        }
    }

    Rectangle {
        id: bubble
        anchors.fill: parent
        radius: Theme.rSm
        color: Theme.textPrimary
    }

    Rectangle {
        width: 8
        height: 8
        radius: 1
        rotation: 45
        x: Math.max(8, Math.min(root.width - 16, anchorPoint.x - root.x - 4))
        y: root.placeBelow ? -4 : root.height - 4
        color: Theme.textPrimary
    }

    Text {
        id: label
        anchors.centerIn: parent
        width: root.fitBounds ? Math.min(implicitWidth, root.width - 8) : implicitWidth
        horizontalAlignment: Text.AlignHCenter
        text: root.text
        font.family: Theme.fontFamily
        font.pixelSize: Theme.fsCaption
        fontSizeMode: root.fitBounds ? Text.HorizontalFit : Text.FixedSize
        minimumPixelSize: 9
        elide: root.fitBounds ? Text.ElideMiddle : Text.ElideNone
        font.weight: Theme.weightMedium
        color: Theme.textOnPrimary
    }
}
