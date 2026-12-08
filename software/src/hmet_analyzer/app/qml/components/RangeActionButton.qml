import QtQuick
import Theme

// Neutral block (white, outlined like a secondary button) with a small number setting above its action:
//   [  -  | ±0.05 |  +  ]
//   [       action      ]
// With horizontal: true it is one 30 px row instead: [ action | - ±0.05 + ].
// A non-empty leadingText (or leadingChevron) splits the vertical action row into two
// equal halves: [ leading | action ] (e.g. previous / next), each with its own signal.
// leadingChevron / actionChevron ("left" | "right") draw a large arrow instead of text.
// caption: a small light label in the top-left corner, left of the setting.
// The number can also be typed. `value` is owned by the caller: edits only emit valueModified(real).
// The action and the setting are disabled separately, so a range without results can still be changed.
Rectangle {
    id: root

    property string text: ""
    property string tooltip: ""
    property real value: 0
    property real from: 0
    property real to: 1
    property real stepSize: 0.01
    property int decimals: 2
    property bool rangeEnabled: true
    property bool actionEnabled: true
    property bool horizontal: false
    // Optional left half of the action row (vertical layout only).
    property string leadingText: ""
    property string leadingChevron: ""
    property string actionChevron: ""
    property string caption: ""
    property bool leadingEnabled: true
    property string leadingTooltip: ""
    property string actionTooltip: ""
    readonly property bool split: (leadingText !== "" || leadingChevron !== "") && !horizontal
    readonly property real captionWidth: caption !== "" && !horizontal ? captionText.implicitWidth + 14 : 0
    // Width of the setting cells in the horizontal layout.
    readonly property int rangeWidth: 124

    readonly property bool editing: field.activeFocus
    readonly property color ink: Theme.textPrimary
    readonly property color lineColor: Theme.borderDefault
    readonly property int lineWidth: 1

    signal valueModified(real value)
    signal clicked()
    signal leadingClicked()

    function request(v) {
        const next = Number(Math.max(root.from, Math.min(root.to, v)).toFixed(root.decimals))
        if (next !== Number(root.value.toFixed(root.decimals)))
            root.valueModified(next)
        field.text = root.value.toFixed(root.decimals)
    }
    function step(dir) { request(root.value + dir * root.stepSize) }
    function commit() {
        const typed = field.text.trim().replace(",", ".")
        const number = Number(typed)
        request(typed === "" || typed === "." || isNaN(number) ? root.value : number)
    }
    // Ends editing when the press is outside the number, so page shortcuts work again.
    function releaseOutside(scenePoint) {
        if (field.activeFocus && !pill.contains(pill.mapFromItem(null, scenePoint.x, scenePoint.y)))
            field.focus = false
    }

    onValueChanged: if (!field.activeFocus) field.text = value.toFixed(decimals)
    Component.onCompleted: field.text = value.toFixed(decimals)

    implicitWidth: 176
    implicitHeight: horizontal ? 30 : 60
    radius: Theme.rSm
    // Neutral fill: the warning meaning lives in the caption, not in a data colour.
    color: Theme.bgSurface
    border.width: 1
    border.color: Theme.borderDefault

    // One cell of the block. The outer corners follow the block's radius.
    component Zone: Item {
        id: zone
        property bool active: true
        property string sign: ""
        property string label: ""
        property string chevron: ""
        property real tl: 0
        property real tr: 0
        property real bl: 0
        property real br: 0
        signal triggered()

        activeFocusOnTab: active
        Keys.onSpacePressed: if (active) triggered()
        Keys.onReturnPressed: if (active) triggered()
        Keys.onEnterPressed: if (active) triggered()

        Rectangle {
            id: zoneBg
            anchors.fill: parent
            topLeftRadius: zone.tl
            topRightRadius: zone.tr
            bottomLeftRadius: zone.bl
            bottomRightRadius: zone.br
            color: Qt.rgba(0, 0, 0, !zone.active ? 0 : (zoneTap.pressed ? 0.16 : (zoneHover.hovered ? 0.08 : 0)))
            Behavior on color { ColorAnimation { duration: Theme.motion.instant } }
        }
        // Drawn instead of Icon: its 1.6 px lines are too thin on the orange.
        Rectangle {
            anchors.centerIn: parent
            visible: zone.sign !== ""
            width: 14
            height: 2
            radius: 1
            color: root.ink
            opacity: zone.active ? 1 : 0.45
        }
        Rectangle {
            anchors.centerIn: parent
            visible: zone.sign === "+"
            width: 2
            height: 14
            radius: 1
            color: root.ink
            opacity: zone.active ? 1 : 0.45
        }
        // Large arrow drawn from two bars, like the - and + above.
        Item {
            anchors.centerIn: parent
            visible: zone.chevron !== ""
            width: 12
            height: 18
            opacity: zone.active ? 1 : 0.45
            readonly property real dir: zone.chevron === "right" ? 1 : -1
            Rectangle {
                x: 6 - width / 2; y: 4.5 - height / 2
                width: 13; height: 3; radius: 1.5
                antialiasing: true
                color: root.ink
                rotation: 45 * parent.dir
            }
            Rectangle {
                x: 6 - width / 2; y: 13.5 - height / 2
                width: 13; height: 3; radius: 1.5
                antialiasing: true
                color: root.ink
                rotation: -45 * parent.dir
            }
        }
        Text {
            anchors.fill: parent
            anchors.leftMargin: 6
            anchors.rightMargin: 6
            visible: zone.label !== ""
            text: zone.label
            elide: Text.ElideRight
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            color: root.ink
            opacity: zone.active ? 1 : 0.45
            font.family: Theme.fontFamily
            font.pixelSize: Theme.fsControlSm
            font.weight: Theme.weightSemibold
            font.features: ({ "tnum": 1 })
        }
        property alias hovered: zoneHover.hovered
        HoverHandler { id: zoneHover; enabled: zone.active }
        TapHandler { id: zoneTap; enabled: zone.active; onTapped: zone.triggered() }
        FocusRing { target: zoneBg; shown: zone.activeFocus; targetRadius: root.radius }
    }

    // Small light caption in the top-left corner, left of the setting.
    Text {
        id: captionText
        objectName: "rangeCaption"
        visible: root.captionWidth > 0
        x: 8
        y: Math.round((rangeRow.height - height) / 2)
        text: root.caption
        color: Theme.textMuted
        font.family: Theme.fontFamily
        font.pixelSize: 10
        font.weight: Theme.weightSemibold
    }

    // Row 1: the setting, as three cells with lines between them
    Item {
        id: rangeRow
        x: root.horizontal ? root.width - root.rangeWidth : root.captionWidth
        width: root.horizontal ? root.rangeWidth : root.width - root.captionWidth
        height: root.horizontal ? root.height : Math.round((root.height - root.lineWidth) / 2)

        Zone {
            id: minus
            objectName: "rangeMinus"
            width: Math.floor((parent.width - pill.width) / 2) - root.lineWidth
            height: parent.height
            sign: "-"
            tl: root.horizontal || root.captionWidth > 0 ? 0 : root.radius
            active: root.rangeEnabled && root.value > root.from + 1e-6
            onTriggered: root.step(-1)
        }
        Rectangle { x: minus.width; width: root.lineWidth; height: parent.height; color: root.lineColor }

        Rectangle {
            id: pill
            objectName: "rangeValue"
            x: minus.width + root.lineWidth
            width: 60
            height: parent.height
            opacity: root.rangeEnabled ? 1 : 0.45
            color: Qt.rgba(1, 1, 1, field.activeFocus ? 1 : (pillHover.hovered ? 0.45 : 0.25))
            border.width: field.activeFocus ? 1 : 0
            border.color: Theme.primary
            Behavior on color { ColorAnimation { duration: Theme.motion.fast } }

            HoverHandler { id: pillHover; enabled: root.rangeEnabled; cursorShape: Qt.IBeamCursor }
            TapHandler { enabled: root.rangeEnabled; onTapped: field.forceActiveFocus() }

            Row {
                anchors.centerIn: parent
                spacing: 1
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: "±"
                    color: root.ink
                    font: field.font
                }
                TextInput {
                    id: field
                    objectName: "rangeField"
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(30, contentWidth + 2)
                    enabled: root.rangeEnabled
                    selectByMouse: true
                    activeFocusOnTab: true
                    inputMethodHints: Qt.ImhFormattedNumbersOnly
                    validator: RegularExpressionValidator { regularExpression: /\d?[.,]?\d{0,2}/ }
                    color: root.ink
                    selectionColor: Theme.primaryBorder
                    selectedTextColor: Theme.textPrimary
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsControl
                    font.weight: Font.Bold
                    font.features: ({ "tnum": 1 })
                    onActiveFocusChanged: {
                        if (activeFocus) {
                            selectAll()
                        } else {
                            root.commit()
                            focus = false
                        }
                    }
                    // Accepted here: these keys are also page shortcuts (Enter confirms the AOI).
                    Keys.onPressed: (event) => {
                        if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
                            event.accepted = true
                            focus = false
                        } else if (event.key === Qt.Key_Escape) {
                            event.accepted = true
                            text = root.value.toFixed(root.decimals)
                            focus = false
                        } else if (event.key === Qt.Key_Up || event.key === Qt.Key_Down) {
                            event.accepted = true
                            root.commit()
                            root.step(event.key === Qt.Key_Up ? 1 : -1)
                        }
                    }
                }
            }
        }

        Rectangle { x: pill.x + pill.width; width: root.lineWidth; height: parent.height; color: root.lineColor }
        Zone {
            id: plus
            objectName: "rangePlus"
            x: pill.x + pill.width + root.lineWidth
            width: parent.width - x
            height: parent.height
            sign: "+"
            tr: root.radius
            br: root.horizontal ? root.radius : 0
            active: root.rangeEnabled && root.value < root.to - 1e-6
            onTriggered: root.step(1)
        }
    }

    Rectangle {
        id: rule
        x: root.horizontal ? rangeRow.x - root.lineWidth : 0
        y: root.horizontal ? 0 : rangeRow.height
        width: root.horizontal ? root.lineWidth : root.width
        height: root.horizontal ? root.height : root.lineWidth
        color: root.lineColor
    }

    // Row 2: the action, or two equal halves [ leading | action ]
    Zone {
        id: leadingZone
        objectName: "rangeLeading"
        visible: root.split
        y: rule.y + rule.height
        width: Math.floor((root.width - root.lineWidth) / 2)
        height: root.height - y
        label: root.leadingChevron !== "" ? "" : root.leadingText
        chevron: root.leadingChevron
        bl: root.radius
        active: root.split && root.leadingEnabled
        onTriggered: root.leadingClicked()
    }
    Rectangle {
        visible: root.split
        x: leadingZone.width
        y: leadingZone.y
        width: root.lineWidth
        height: leadingZone.height
        color: root.lineColor
    }
    Zone {
        id: actionZone
        objectName: "rangeAction"
        x: root.split ? leadingZone.width + root.lineWidth : 0
        y: root.horizontal ? 0 : rule.y + rule.height
        width: root.horizontal ? rule.x : root.width - x
        height: root.height - y
        label: root.actionChevron !== "" ? "" : root.text
        chevron: root.actionChevron
        tl: root.horizontal ? root.radius : 0
        bl: root.split ? 0 : root.radius
        br: root.horizontal ? 0 : root.radius
        active: root.actionEnabled
        onTriggered: root.clicked()
    }
    Tooltip {
        target: leadingZone
        text: root.leadingTooltip
        shown: root.split && root.leadingTooltip !== "" && leadingZone.hovered
        fitBounds: root.parent
    }
    Tooltip {
        target: actionZone
        text: root.actionTooltip
        shown: root.actionTooltip !== "" && actionZone.hovered
        fitBounds: root.parent
    }

    // Only over the number: over - and + it would cover the buttons above during repeated clicks.
    Tooltip {
        target: rangeRow
        text: root.tooltip
        shown: root.tooltip !== "" && pillHover.hovered && !field.activeFocus
        fitBounds: root.parent
    }
}
