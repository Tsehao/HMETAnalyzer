import QtQuick
import Theme

// Sidebar navigation tree (UI_REDESIGN_PLAN section 3, sheet .nav*).
//   model: [ {type: "group", text: "Analysis"},
//            {type: "item", key: "run", text: "Run monitor", icon: "target", status: "running", count: 0},
//            {type: "item", key: "analysis", text: "Analysis", icon: "sync",
//             children: [{key: "rec", text: "Recordings"}, {key: "aoi", text: "AOI define", status: "done"}]} ]
// Items are 36 px, children 32 px, group headings 11 px uppercase.
// collapsed: true gives the 64 px icon rail (icons only, children hidden, parent highlighted when a child is active).
// Rows live in one flat Column so that a single highlight block can follow the active row (A1).
Item {
    id: root

    property var model: []
    property string currentKey: ""
    property bool collapsed: false
    // Forces the hover look on one row key (gallery / sheet states).
    property string forceHoverKey: ""
    property Item clipContainer: null
    property Item fitContainer: null
    signal activated(string key)

    width: collapsed ? Theme.sidebarWCollapsed : Theme.sidebarW
    height: list.height

    property var _rows: []
    property var _parentOf: ({})
    property var _childrenOf: ({})
    property var expandedMap: ({})
    property Item activeRow: null

    // Key whose row carries the highlight: in rail mode or when the parent is collapsed, an active child lights its parent.
    readonly property string highlightKey: (_parentOf[currentKey] !== undefined && (collapsed || expandedMap[_parentOf[currentKey]] !== true)) ? _parentOf[currentKey] : currentKey

    function rebuild() {
        const rows = []
        const parentOf = {}
        const childrenOf = {}
        const expanded = {}
        const entries = model || []
        for (let e of entries) {
            if (e.type === "group") {
                rows.push({ kind: "group", text: e.text || "" })
                continue
            }
            const kids = e.children || []
            rows.push({ kind: "item", key: e.key, text: e.text || "", icon: e.icon || "",
                        status: e.status || "", count: e.count || 0, disabled: e.disabled === true,
                        hasChildren: kids.length > 0 })
            childrenOf[e.key] = kids.map(c => c.key)
            for (let c of kids) {
                parentOf[c.key] = e.key
                rows.push({ kind: "child", key: c.key, text: c.text || "", status: c.status || "",
                            count: c.count || 0, disabled: c.disabled === true, parentKey: e.key })
            }
        }
        _parentOf = parentOf
        _childrenOf = childrenOf
        if (parentOf[currentKey] !== undefined)
            expanded[parentOf[currentKey]] = true
        expandedMap = expanded
        _rows = rows
        Qt.callLater(refreshActive)
    }

    function isExpanded(k) { return expandedMap[k] === true }
    function setExpanded(k, v) {
        const m = Object.assign({}, expandedMap)
        m[k] = v
        expandedMap = m
    }
    function select(key) {
        currentKey = key
        root.activated(key)
    }
    // Parent click: expands and activates the first child. A second click on an open parent whose child
    // is active collapses it again. In collapsed rail mode, open a child page directly (skipping Welcome).
    function clickRow(r) {
        if (!r || r.disabled || r.kind === "group") return
        if (r.kind === "item" && r.hasChildren) {
            const kids = _childrenOf[r.key] || []
            if (root.collapsed) {
                if (kids.length > 0) {
                    if (currentKey === "welcome" && kids.length > 1)
                        select(kids[1])
                    else
                        select(kids[0])
                }
                return
            }
            if (isExpanded(r.key) && kids.indexOf(currentKey) >= 0) {
                setExpanded(r.key, false)
                return
            }
            setExpanded(r.key, true)
            if (kids.length > 0 && kids.indexOf(currentKey) < 0)
                select(kids[0])
            return
        }
        select(r.key)
    }
    function refreshActive() {
        let found = null
        const target = root.highlightKey
        if (target !== "") {
            for (let i = 0; i < rowRep.count; ++i) {
                const it = rowRep.itemAt(i)
                if (it && !it.isGroup && it.rowKey === target) { found = it; break }
            }
        }
        activeRow = found
    }

    onModelChanged: rebuild()
    onCurrentKeyChanged: {
        const p = _parentOf[currentKey]
        if (p !== undefined) setExpanded(p, true)
    }
    onHighlightKeyChanged: refreshActive()
    onCollapsedChanged: refreshActive()
    Component.onCompleted: rebuild()

    Column {
        id: list
        width: root.width

        Repeater {
            id: rowRep
            model: root._rows
            onCountChanged: Qt.callLater(root.refreshActive)

            delegate: Item {
                id: row
                required property var modelData

                readonly property string kind: modelData.kind
                readonly property bool isGroup: kind === "group"
                readonly property bool isChild: kind === "child"
                readonly property string rowKey: modelData.key || ""
                readonly property bool disabled: modelData.disabled === true
                readonly property bool childOpen: isChild && root.isExpanded(modelData.parentKey) && !root.collapsed
                readonly property bool isActive: !isGroup && rowKey !== "" && rowKey === root.highlightKey
                readonly property bool isOpenParent: kind === "item" && root.isExpanded(rowKey)
                readonly property bool hovered: (hover.hovered && !disabled) || (root.forceHoverKey !== "" && root.forceHoverKey === rowKey)
                readonly property real pillX: isChild ? 40 : (root.collapsed ? 10 : 8)
                readonly property real pillW: isChild ? width - 48 : (root.collapsed ? 44 : width - 16)

                z: row.hovered ? 50 : (row.isActive ? 2 : 1)
                width: root.width
                // A2 children container: height 0 -> content (per child row, same timing)
                height: isGroup ? (root.collapsed ? 21 : 34) : (isChild ? (childOpen ? 32 : 0) : 36)
                Behavior on height {
                    NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
                }
                opacity: (isChild && !childOpen) ? 0 : 1
                // A2 children fade
                Behavior on opacity {
                    NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
                }
                clip: isChild
                visible: height > 0.5
                activeFocusOnTab: !isGroup && !disabled && (!isChild || childOpen)

                Keys.onReturnPressed: root.clickRow(modelData)
                Keys.onSpacePressed: root.clickRow(modelData)

                HoverHandler { id: hover; enabled: !row.isGroup && !row.disabled }
                TapHandler {
                    enabled: !row.isGroup && !row.disabled
                    gesturePolicy: TapHandler.ReleaseWithinBounds
                    onTapped: root.clickRow(row.modelData)
                }

                // Group heading (expanded) or divider (rail)
                Text {
                    visible: row.isGroup && !root.collapsed
                    x: 18
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 6
                    text: row.modelData.text || ""
                    font.family: Theme.fontFamily
                    font.pixelSize: Theme.fsMicro
                    font.weight: Theme.weightSemibold
                    font.capitalization: Theme.groupCapitalization
                    font.letterSpacing: Theme.trackingGroup
                    color: Theme.textMuted
                }
                Rectangle {
                    visible: row.isGroup && root.collapsed
                    x: 8
                    y: 10
                    width: 48
                    height: 1
                    color: Theme.borderDefault
                }

                // Row box: hover background and focus target
                Rectangle {
                    id: pill
                    visible: !row.isGroup
                    x: row.pillX
                    y: 0
                    width: row.pillW
                    height: row.height
                    radius: row.isChild ? Theme.rSm : Theme.rMd
                    color: (row.hovered && !row.isActive) ? Theme.bgHover : "transparent"
                }
                FocusRing {
                    target: pill
                    shown: row.activeFocus
                    targetRadius: pill.radius
                }

                // Child indicator: 2 px primary bar on the children border line (sheet .nav-child.active::before)
                Rectangle {
                    visible: row.isChild && row.isActive
                    x: 27
                    anchors.verticalCenter: parent.verticalCenter
                    width: 2
                    height: 20
                    radius: 1
                    color: Theme.primary
                }
                // Children border line
                Rectangle {
                    visible: row.isChild
                    x: 27
                    y: 0
                    width: 1
                    height: parent.height
                    color: Theme.borderDefault
                }

                Icon {
                    x: row.pillX + (root.collapsed ? (row.pillW - width) / 2 : 10)
                    anchors.verticalCenter: parent.verticalCenter
                    name: row.kind === "item" ? (row.modelData.icon || "") : ""
                    size: 18
                    color: row.isActive ? Theme.primary : ((row.hovered || row.isOpenParent) ? Theme.textPrimary : Theme.textSecondary)
                }

                Text {
                    id: label
                    visible: !row.isGroup && !root.collapsed
                    x: row.pillX + (row.isChild ? 10 : (row.modelData.icon ? 38 : 10))
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(0, row.pillX + row.pillW - 10 - trailing.width - 8 - x)
                    text: row.modelData.text || ""
                    elide: Text.ElideRight
                    font.family: Theme.fontFamily
                    font.pixelSize: row.isChild ? Theme.fsControl : Theme.fsBody
                    font.weight: row.isActive ? Theme.weightSemibold : Theme.weightMedium
                    color: row.isActive ? Theme.primary
                           : ((row.hovered || row.isOpenParent) ? Theme.textPrimary : Theme.textSecondary)
                }

                // Trailing: status dot, 20 px primary count badge, chevron (parents only)
                Row {
                    id: trailing
                    visible: !row.isGroup && !root.collapsed
                    height: 20
                    anchors.right: parent.right
                    anchors.rightMargin: 18
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8

                    Item {
                        visible: (row.modelData.status || "") !== ""
                        width: 8
                        height: 20
                        StatusDot {
                            anchors.centerIn: parent
                            status: row.modelData.status || "none"
                        }
                    }
                    Rectangle {
                        visible: (row.modelData.count || 0) > 0
                        width: Math.max(20, countText.implicitWidth + 12)
                        height: 20
                        radius: 10
                        color: Theme.primary
                        Text {
                            id: countText
                            anchors.centerIn: parent
                            text: String(row.modelData.count || 0)
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Font.DemiBold
                            font.features: { "tnum": 1 }
                            color: Theme.textOnPrimary
                        }
                    }
                    Item {
                        visible: row.modelData.hasChildren === true
                        width: 14
                        height: 20
                        Icon {
                            anchors.centerIn: parent
                            name: "chev-right"
                            size: 14
                            color: Theme.textMuted
                            rotation: root.isExpanded(row.rowKey) ? 90 : 0
                            // A2 chevron rotate
                            Behavior on rotation {
                                NumberAnimation { duration: Theme.motion.base; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard }
                            }
                        }
                    }
                }

                // Rail: label tooltip on hover (icon-only mode)
                Tooltip {
                    target: pill
                    text: row.modelData.text || ""
                    shown: root.collapsed && row.kind === "item" && row.hovered
                    clipBounds: root.clipContainer
                    fitBounds: root.fitContainer
                }

                // Rail: status dot on the icon corner
                StatusDot {
                    visible: root.collapsed && !row.isGroup && (row.modelData.status || "") !== ""
                    status: row.modelData.status || "none"
                    x: row.pillX + row.pillW - 13
                    y: 6
                }
            }
        }
    }

    // A1 single highlight block: slides and resizes to the active row.
    Rectangle {
        id: highlight
        z: -1
        visible: root.activeRow !== null
        x: root.activeRow ? root.activeRow.pillX : 0
        width: root.activeRow ? root.activeRow.pillW : 0
        y: root.activeRow ? root.activeRow.y : 0
        height: root.activeRow ? root.activeRow.height : 0
        radius: (root.activeRow && root.activeRow.isChild) ? Theme.rSm : Theme.rMd
        color: Theme.primarySubtle
        Behavior on y {
            NumberAnimation { duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring }
        }
        Behavior on height {
            NumberAnimation { duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring }
        }
        Behavior on x {
            NumberAnimation { duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring }
        }
        Behavior on width {
            NumberAnimation { duration: Theme.motion.page; easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.spring }
        }
    }
}
