import QtQuick
import Theme

// One numbered workflow step with an animated expand and collapse.
Item {
    id: root

    property int number: 1
    property string title: ""
    property string summary: ""
    property bool expanded: false
    property bool done: false
    property bool locked: false
    default property alias content: body.data

    signal toggled()
    // A click on a locked header: the page explains what has to be done first.
    signal lockedTapped()

    // Only the open/close moves animate; nested sections drive the height themselves.
    property bool _animating: false

    implicitHeight: header.height + reveal.height
    height: implicitHeight

    onExpandedChanged: {
        _animating = Theme.dur(Theme.motion.page) > 0
        settle.restart()
    }

    Timer {
        id: settle
        interval: Theme.motion.page + 20
        onTriggered: root._animating = false
    }

    Rectangle {
        id: header
        width: root.width
        height: 44
        color: root.expanded ? Theme.primarySubtle
                             : (hover.hovered && !root.locked ? Theme.bgSubtle : Theme.bgSurface)
        Behavior on color { ColorAnimation { duration: Theme.dur(Theme.motion.base) } }

        activeFocusOnTab: !root.locked
        Keys.onSpacePressed: root.locked ? root.lockedTapped() : root.toggled()
        Keys.onReturnPressed: root.locked ? root.lockedTapped() : root.toggled()

        HoverHandler {
            id: hover
            cursorShape: root.locked ? Qt.ForbiddenCursor : Qt.PointingHandCursor
        }
        TapHandler {
            onTapped: root.locked ? root.lockedTapped() : root.toggled()
        }

        Rectangle {
            id: badge
            x: Theme.sp4
            anchors.verticalCenter: parent.verticalCenter
            width: 24
            height: 24
            radius: height / 2
            color: root.done ? Theme.primarySubtle : (root.expanded ? Theme.primary : Theme.bgSubtle)
            border.width: root.expanded ? 0 : 1
            border.color: Theme.borderDefault
            Behavior on color { ColorAnimation { duration: Theme.dur(Theme.motion.base) } }

            Text {
                anchors.centerIn: parent
                visible: !root.done
                text: root.number
                color: root.expanded ? "#FFFFFF" : (root.locked ? Theme.textDisabled : Theme.textSecondary)
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
            }
            Icon {
                anchors.centerIn: parent
                visible: root.done
                name: "check"
                size: 14
                color: Theme.textSecondary
            }
        }

        Column {
            x: badge.x + badge.width + Theme.sp3
            anchors.verticalCenter: parent.verticalCenter
            width: chev.x - x - Theme.sp2
            spacing: 1

            Text {
                width: parent.width
                text: root.title
                elide: Text.ElideRight
                color: root.locked ? Theme.textDisabled : (root.expanded ? Theme.primary : Theme.textPrimary)
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsLabel
                font.weight: Font.DemiBold
            }
            Text {
                width: parent.width
                visible: text !== ""
                text: root.summary
                elide: Text.ElideRight
                color: Theme.textMuted
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
                font.features: { "tnum": 1 }
            }
        }

        Icon {
            id: chev
            x: parent.width - width - Theme.sp4
            anchors.verticalCenter: parent.verticalCenter
            name: "chev-right"
            size: 16
            color: root.locked ? Theme.borderStrong : Theme.textMuted
            rotation: root.expanded ? 90 : 0
            Behavior on rotation {
                NumberAnimation {
                    duration: Theme.dur(Theme.motion.page)
                    easing.type: Easing.Bezier
                    easing.bezierCurve: Theme.easing.standard
                }
            }
        }

        FocusRing {
            target: header
            targetRadius: Theme.rSm
        }
    }

    Item {
        id: reveal
        y: header.height
        width: root.width
        // Dropdowns must not be cut off once the step has settled open.
        clip: root._animating || !root.expanded
        height: root.expanded ? body.implicitHeight + 2 * Theme.sp3 : 0
        visible: height > 0

        Behavior on height {
            enabled: root._animating
            NumberAnimation {
                duration: Theme.dur(Theme.motion.page)
                easing.type: Easing.Bezier
                easing.bezierCurve: Theme.easing.standard
            }
        }
        // M10: the step body fades in once the height is half open and out early on close.
        ContentReveal {
            target: body
            shown: root.expanded
            duration: Theme.motion.page
        }

        Column {
            id: body
            x: Theme.sp4
            y: Theme.sp3
            width: reveal.width - 2 * Theme.sp4
            spacing: Theme.sp2
        }
    }
}
