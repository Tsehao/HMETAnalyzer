import QtQuick
import QtQuick.Layouts
import Theme

// Layered top-down processing lineage tree inside a rounded, flat frame.
// Light surfaces, 1 px borders, one graphite primary; status uses Badge tones.
// Cards glide when the tree re-centres, wires follow the cards and new cards fade in.
// Deletes are shown by DeleteBurst: a leaf bursts its card, a cascade bursts its whole branch.
Rectangle {
    id: root

    property var nodes: []
    property var edges: []
    property string selectedNodeId: ""
    property string cascadeNodeId: ""
    property bool busy: false
    // Status pill pinned to the top-right corner while the lineage loads. It overlays the canvas.
    property bool loading: false
    property string loadingText: ""

    signal nodeSelected(string nodeId)
    signal leafDeleteConfirmed(string nodeId)
    signal cascadeDeleteRequested(string nodeId, string title, int descendantCount, string totalSizeText)

    readonly property int cardWidth: 208
    readonly property int cardHeight: 84
    readonly property int colGap: 12
    readonly property int rowGap: 10
    readonly property int lanePadY: 12
    readonly property int labelColWidth: 68

    // Delete control of the first deletable card (null when there is none). The onboarding tour anchors to it.
    readonly property Item firstDeleteControl: _findFirstDeleteControl(_deleteProbe)

    property string hoverCascadeId: ""
    property int canvasW: 640
    property int canvasH: 640
    property var upstreamIds: ({})
    property var cascadeIds: ({})
    property var wireList: []
    property var _cachedGraph: ({
        byId: ({}),
        childrenMap: ({}),
        posMap: ({}),
        positionedNodes: []
    })
    // Motion gate: false until one layout has been shown, so the first layout places cards at once.
    property bool _treeShown: false
    property bool _animateLayout: false
    // Bumped after every model change so firstDeleteControl is read again.
    property int _deleteProbe: 0

    ListModel { id: stageBandsModel }
    ListModel { id: nodeListModel }

    function formatBytes(bytes) {
        var val = Math.max(0, Number(bytes || 0))
        if (val <= 0) return qsTr("0 B")
        var units = ["B", "KB", "MB", "GB"]
        var idx = 0
        while (val >= 1024 && idx < units.length - 1) {
            val /= 1024
            idx += 1
        }
        return idx === 0 ? (Math.round(val) + " B") : (val.toFixed(1) + " " + units[idx])
    }

    function stageFallbackName(layer) {
        if (layer === 0) return qsTr("Recording")
        if (layer === 1) return qsTr("Sync")
        if (layer === 2) return qsTr("Events")
        if (layer === 3) return qsTr("AOI")
        if (layer === 4) return qsTr("Epochs")
        return qsTr("Statistics")
    }

    function _syncListModel(listModel, newItems, keyField) {
        var newMap = {}
        for (var i = 0; i < newItems.length; ++i)
            newMap[String(newItems[i][keyField])] = newItems[i]

        for (var idx = listModel.count - 1; idx >= 0; --idx) {
            var existingKey = String(listModel.get(idx)[keyField])
            if (!newMap.hasOwnProperty(existingKey))
                listModel.remove(idx, 1)
        }

        for (var targetIdx = 0; targetIdx < newItems.length; ++targetIdx) {
            var item = newItems[targetIdx]
            var itemKey = String(item[keyField])
            var foundIdx = -1
            for (var k = targetIdx; k < listModel.count; ++k) {
                if (String(listModel.get(k)[keyField]) === itemKey) {
                    foundIdx = k
                    break
                }
            }
            if (foundIdx === -1) {
                listModel.insert(targetIdx, item)
            } else {
                if (foundIdx !== targetIdx)
                    listModel.move(foundIdx, targetIdx, 1)
                listModel.set(targetIdx, item)
            }
        }
    }

    // Ids of a branch, the root first.
    function _subtreeIds(nodeId) {
        var childrenMap = (root._cachedGraph && root._cachedGraph.childrenMap) || ({})
        var out = []
        var seen = ({})
        var stack = [String(nodeId || "")]
        while (stack.length > 0) {
            var cur = stack.pop()
            if (seen[cur])
                continue
            seen[cur] = true
            out.push(cur)
            var kids = childrenMap[cur] || []
            for (var k = 0; k < kids.length; ++k)
                stack.push(kids[k].id)
        }
        return out
    }

    function _delegateFor(nodeId) {
        for (var i = 0; i < nodeRepeater.count; ++i) {
            var item = nodeRepeater.itemAt(i)
            if (item && item.nodeId === nodeId)
                return item
        }
        return null
    }

    // Live card anchors by id, read from the delegates so wires follow the cards while they glide.
    function _liveAnchors() {
        var out = ({})
        for (var i = 0; i < nodeRepeater.count; ++i) {
            var item = nodeRepeater.itemAt(i)
            if (item)
                out[item.nodeId] = { cx: item.x + item.width / 2, top: item.y, bottom: item.y + item.height }
        }
        return out
    }

    // `probe` only exists so the binding of firstDeleteControl is evaluated again after a model change.
    function _findFirstDeleteControl(probe) {
        for (var i = 0; i < nodeRepeater.count; ++i) {
            var item = nodeRepeater.itemAt(i)
            if (item && item.hasDelete)
                return item.deleteControl
        }
        return null
    }

    // The delete control of a card, or null (a dialog about that card grows from it).
    function deleteControlFor(nodeId) {
        for (var i = 0; i < nodeRepeater.count; ++i) {
            var item = nodeRepeater.itemAt(i)
            if (item && item.nodeId === String(nodeId) && item.hasDelete)
                return item.deleteControl
        }
        return null
    }

    // Keeps one armed control at a time: arming a leaf closes the others.
    function _disarmOthers(except) {
        for (var i = 0; i < nodeRepeater.count; ++i) {
            var item = nodeRepeater.itemAt(i)
            if (item && item.leafControl && item.leafControl !== except && item.leafControl.armed)
                item.leafControl.disarm()
        }
    }

    function _bumpDeleteProbe() {
        root._deleteProbe += 1
    }

    function _enableLayoutMotion() {
        if (root._treeShown)
            root._animateLayout = true
    }

    // Cascade request for a card with children: selects it and reports the size of its whole branch.
    function _requestCascade(nodeId, title) {
        root.nodeSelected(nodeId)
        var ids = root._subtreeIds(nodeId)
        var pos = root._cachedGraph.posMap || ({})
        var totalB = 0
        for (var i = 0; i < ids.length; ++i) {
            if (pos[ids[i]])
                totalB += Number(pos[ids[i]].sizeBytes || 0)
        }
        root.cascadeDeleteRequested(nodeId, title, Math.max(0, ids.length - 1), root.formatBytes(totalB))
    }

    function updateHighlights() {
        var cg = root._cachedGraph || {}
        var byId = cg.byId || ({})
        var childrenMap = cg.childrenMap || ({})
        var posMap = cg.posMap || ({})
        var positionedNodes = cg.positionedNodes || []

        var upIds = {}
        var curId = root.selectedNodeId
        while (curId && byId[curId]) {
            upIds[curId] = true
            curId = byId[curId].parentId
        }
        var activeCascadeRoot = root.cascadeNodeId !== "" ? root.cascadeNodeId : root.hoverCascadeId
        var casIds = {}
        if (activeCascadeRoot && byId[activeCascadeRoot]) {
            var stack = [activeCascadeRoot]
            while (stack.length > 0) {
                var cur = stack.pop()
                casIds[cur] = true
                var ch = childrenMap[cur] || []
                for (var m = 0; m < ch.length; ++m)
                    stack.push(ch[m].id)
            }
        }

        var wires = []
        for (var pIdx = 0; pIdx < positionedNodes.length; ++pIdx) {
            var pNode = positionedNodes[pIdx]
            var chList = childrenMap[pNode.id] || []
            for (var cIdx = 0; cIdx < chList.length; ++cIdx) {
                var chPos = posMap[chList[cIdx].id]
                if (!chPos) continue
                wires.push({
                    fromId: pNode.id,
                    toId: chPos.id,
                    x1: pNode.cx,
                    y1: pNode.botY,
                    x2: chPos.cx,
                    y2: chPos.topY,
                    cascade: Boolean(casIds[pNode.id] && casIds[chPos.id]),
                    upstream: Boolean(!casIds[chPos.id] && upIds[pNode.id] && upIds[chPos.id])
                })
            }
        }

        root.upstreamIds = upIds
        root.cascadeIds = casIds
        root.wireList = wires
        wiresCanvas.requestPaint()
    }

    function rebuildLayout() {
        var list = root.nodes || []
        if (!list.length) {
            root.canvasW = Math.max(400, flick.width)
            root.canvasH = Math.max(320, flick.height)
            root._cachedGraph = {
                byId: ({}),
                childrenMap: ({}),
                posMap: ({}),
                positionedNodes: []
            }
            root._treeShown = false
            root._animateLayout = false
            _syncListModel(stageBandsModel, [], "bandKey")
            _syncListModel(nodeListModel, [], "id")
            updateHighlights()
            Qt.callLater(root._bumpDeleteProbe)
            return
        }

        var byId = {}
        var childrenMap = {}
        var rootNode = list[0]
        for (var i = 0; i < list.length; ++i) {
            var n = list[i]
            byId[n.id] = n
            childrenMap[n.id] = []
            if (!n.parentId || n.parentId === "")
                rootNode = n
        }
        for (var j = 0; j < list.length; ++j) {
            var item = list[j]
            if (item.parentId && childrenMap[item.parentId] !== undefined)
                childrenMap[item.parentId].push(item)
        }

        // Compute sub-row depth within each stage (handles stacked same-stage children cleanly).
        var subRowMap = {}
        var maxSubRowsPerLayer = [0, 0, 0, 0, 0, 0]
        function assignSubRows(node, parentSubRow, parentLayer) {
            var lyr = Math.max(0, Math.min(5, Number(node.layer || 0)))
            var sr = (lyr === parentLayer) ? (parentSubRow + 1) : 0
            subRowMap[node.id] = sr
            if (sr + 1 > maxSubRowsPerLayer[lyr])
                maxSubRowsPerLayer[lyr] = sr + 1
            var kids = childrenMap[node.id] || []
            for (var k = 0; k < kids.length; ++k)
                assignSubRows(kids[k], sr, lyr)
        }
        assignSubRows(rootNode, 0, -1)

        // Stage vertical bands (only active stages with >= 1 node so no empty dangling rows appear).
        var stageBands = []
        var bandByLayer = {}
        var curY = 8
        for (var lyrIdx = 0; lyrIdx <= 5; ++lyrIdx) {
            var rowsCount = maxSubRowsPerLayer[lyrIdx]
            if (rowsCount <= 0)
                continue
            var bandH = rowsCount * cardHeight
                + Math.max(0, rowsCount - 1) * rowGap
                + 2 * lanePadY
            var band = {
                bandKey: String(lyrIdx),
                layer: lyrIdx,
                name: stageFallbackName(lyrIdx),
                top: curY,
                height: bandH
            }
            stageBands.push(band)
            bandByLayer[lyrIdx] = band
            curY += bandH
        }
        var totalH = curY + 12

        // Bottom-up subtree width measurement for overlap-free fan-out.
        var widths = {}
        function measureWidth(node) {
            var kids = childrenMap[node.id] || []
            if (kids.length === 0) {
                widths[node.id] = cardWidth
                return cardWidth
            }
            var sum = 0
            for (var k = 0; k < kids.length; ++k) {
                sum += measureWidth(kids[k])
                if (k > 0) sum += colGap
            }
            var w = Math.max(cardWidth, sum)
            widths[node.id] = w
            return w
        }
        var treeW = measureWidth(rootNode)
        var availW = Math.max(420, flick.width - labelColWidth - 24)
        var totalW = Math.max(flick.width, labelColWidth + treeW + 32)
        var startX = labelColWidth + Math.max(12, (Math.max(availW, treeW) - treeW) / 2)

        var posMap = {}
        var positionedNodes = []
        function place(node, leftX) {
            var myW = widths[node.id]
            var cx = leftX + myW / 2
            var x = cx - cardWidth / 2
            var lyr = Math.max(0, Math.min(5, Number(node.layer || 0)))
            var sr = subRowMap[node.id] || 0
            var y = bandByLayer[lyr].top + lanePadY + sr * (cardHeight + rowGap)
            var kids = childrenMap[node.id] || []
            var copy = {
                id: String(node.id || ""),
                parentId: String(node.parentId || ""),
                layer: lyr,
                typeLabel: String(node.typeLabel || ""),
                title: String(node.title || ""),
                meta: String(node.meta || ""),
                sizeBytes: Number(node.sizeBytes || 0),
                sizeText: String(node.sizeText || ""),
                deletable: Boolean(node.deletable),
                isProtected: Boolean(node.protected),
                active: Boolean(node.active),
                draft: Boolean(node.draft),
                hasChildren: kids.length > 0,
                hasParent: Boolean(node.parentId && byId[node.parentId]),
                x: x,
                y: y,
                cx: cx,
                topY: y,
                botY: y + cardHeight
            }
            posMap[node.id] = copy
            positionedNodes.push(copy)

            if (kids.length > 0) {
                var childrenW = 0
                for (var k = 0; k < kids.length; ++k) {
                    childrenW += widths[kids[k].id]
                    if (k > 0) childrenW += colGap
                }
                var cursor = cx - childrenW / 2
                for (var c = 0; c < kids.length; ++c) {
                    place(kids[c], cursor)
                    cursor += widths[kids[c].id] + colGap
                }
            }
        }
        place(rootNode, startX)

        root.canvasW = totalW
        root.canvasH = totalH
        root._cachedGraph = {
            byId: byId,
            childrenMap: childrenMap,
            posMap: posMap,
            positionedNodes: positionedNodes
        }
        // The first layout of a tree is shown at once; motion starts one frame later.
        if (!root._treeShown) {
            root._treeShown = true
            root._animateLayout = false
            Qt.callLater(root._enableLayoutMotion)
        }
        _syncListModel(stageBandsModel, stageBands, "bandKey")
        _syncListModel(nodeListModel, positionedNodes, "id")
        updateHighlights()
        Qt.callLater(root._bumpDeleteProbe)
    }

    // Bursts every card of the branch, the root first. The page calls this before the view-model
    // removes the branch, so the delegates still exist. Appends, so a burst still in flight keeps running.
    function burstNode(nodeId) {
        var ids = root._subtreeIds(nodeId)
        for (var i = 0; i < ids.length; ++i) {
            var item = root._delegateFor(ids[i])
            if (item)
                deleteBurst.burstFrom(item, true)
        }
    }

    onNodesChanged: {
        _disarmOthers(null)
        hoverCascadeId = ""
        rebuildLayout()
    }
    onSelectedNodeIdChanged: updateHighlights()
    onCascadeNodeIdChanged: updateHighlights()
    onHoverCascadeIdChanged: updateHighlights()
    onWidthChanged: rebuildLayout()

    color: Theme.bgCanvas
    radius: Theme.rMd
    border.width: 1
    border.color: Theme.borderDefault
    clip: true

    // Scrollable tree canvas: flat background, no dots, drag to pan.
    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: root.canvasW
        contentHeight: root.canvasH
        flickableDirection: Flickable.AutoFlickDirection
        interactive: true
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        onWidthChanged: root.rebuildLayout()

        Item {
            id: graphPlane
            width: root.canvasW
            height: root.canvasH

            MouseArea {
                anchors.fill: parent
                acceptedButtons: Qt.NoButton
                cursorShape: flick.dragging ? Qt.ClosedHandCursor : Qt.OpenHandCursor
            }

            // Lanes: quiet label on the left and a 1 px rule between lanes. They glide when the layout moves.
            Repeater {
                model: stageBandsModel
                delegate: Item {
                    x: 0
                    y: model.top
                    width: root.canvasW
                    height: model.height

                    Behavior on y {
                        NumberAnimation {
                            duration: root._animateLayout ? Theme.dur(Theme.motion.base) : 0
                            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                        }
                    }
                    Behavior on height {
                        NumberAnimation {
                            duration: root._animateLayout ? Theme.dur(Theme.motion.base) : 0
                            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                        }
                    }

                    Rectangle {
                        visible: index > 0
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        height: 1
                        color: Theme.borderDefault
                    }

                    Text {
                        x: 12
                        anchors.verticalCenter: parent.verticalCenter
                        text: model.name
                        color: Theme.textSecondary
                        font.family: Theme.fontFamily
                        font.pixelSize: Theme.fsLabel
                        font.weight: Theme.weightSemibold
                    }
                }
            }

            // Wires: 1.5 px borderStrong; the selected path 2 px primary; a cascade 2 px danger.
            // The endpoints come from the live delegates, so wires follow the cards while they glide.
            Canvas {
                id: wiresCanvas
                anchors.fill: parent
                onPaint: {
                    var ctx = getContext("2d")
                    ctx.clearRect(0, 0, width, height)
                    var wires = root.wireList || []
                    var live = root._liveAnchors()
                    for (var i = 0; i < wires.length; ++i) {
                        var w = wires[i]
                        var fromA = live[w.fromId]
                        var toA = live[w.toId]
                        var x1 = fromA ? fromA.cx : w.x1
                        var y1 = fromA ? fromA.bottom : w.y1
                        var x2 = toA ? toA.cx : w.x2
                        var y2 = toA ? toA.top : w.y2
                        var dy = Math.max(16, (y2 - y1) * 0.55)
                        ctx.beginPath()
                        ctx.moveTo(x1, y1)
                        ctx.bezierCurveTo(x1, y1 + dy, x2, y2 - dy, x2, y2)
                        ctx.strokeStyle = w.cascade ? String(Theme.danger) : (w.upstream ? String(Theme.primary) : String(Theme.borderStrong))
                        ctx.lineWidth = (w.cascade || w.upstream) ? 2 : 1.5
                        ctx.stroke()
                    }
                }
            }

            // Cards: persistent ListModel, updated in place. Card body 208 x 84, 1 px frame, rMd.
            // Lines: type label + status badge; title; meta. The delete control sits on lines 2-3.
            Repeater {
                id: nodeRepeater
                model: nodeListModel
                delegate: Item {
                    id: nodeWrap
                    readonly property string nodeId: String(model.id)
                    readonly property bool isCascade: Boolean(root.cascadeIds[nodeId])
                    readonly property bool isSelected: root.selectedNodeId === nodeId
                    readonly property bool isUpstream: !isSelected && Boolean(root.upstreamIds[nodeId])
                    readonly property bool isLit: isSelected || isUpstream
                    readonly property bool hasDelete: Boolean(model.deletable)
                    readonly property bool isArmed: leafDelete.armed
                    readonly property Item leafControl: leafDelete
                    readonly property Item deleteControl: model.hasChildren ? cascadeDelete : leafDelete

                    x: model.x
                    y: model.y
                    width: root.cardWidth
                    height: root.cardHeight

                    // Cards glide to their new slots when the tree re-centres.
                    Behavior on x {
                        NumberAnimation {
                            duration: root._animateLayout ? Theme.dur(Theme.motion.base) : 0
                            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                        }
                    }
                    Behavior on y {
                        NumberAnimation {
                            duration: root._animateLayout ? Theme.dur(Theme.motion.base) : 0
                            easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                        }
                    }
                    onXChanged: wiresCanvas.requestPaint()
                    onYChanged: wiresCanvas.requestPaint()

                    // A card added by a refresh fades in; the first layout shows it at once.
                    NumberAnimation {
                        id: introFade
                        target: nodeWrap
                        property: "opacity"
                        from: 0
                        to: 1
                        duration: Theme.fade(Theme.motion.base)
                        easing.type: Easing.Bezier; easing.bezierCurve: Theme.easing.standard
                    }
                    Component.onCompleted: {
                        if (root._animateLayout) {
                            opacity = 0
                            introFade.start()
                        }
                    }

                    // Card body: a click selects the card; hover tints the border.
                    Rectangle {
                        id: cardBody
                        anchors.fill: parent
                        radius: Theme.rMd
                        color: nodeWrap.isCascade ? Theme.dangerSubtle
                            : (nodeWrap.isSelected ? Theme.primarySubtle : Theme.bgSurface)
                        border.width: 1
                        border.color: nodeWrap.isCascade ? Theme.danger
                            : (nodeWrap.isSelected ? Theme.primary
                            : (nodeWrap.isUpstream ? Theme.primaryBorder
                            : (cardHover.hovered ? Theme.borderStrong : Theme.borderDefault)))
                        Behavior on color { ColorAnimation { duration: Theme.dur(Theme.motion.fast) } }
                        Behavior on border.color { ColorAnimation { duration: Theme.dur(Theme.motion.fast) } }

                        HoverHandler { id: cardHover }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: flick.dragging ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                            onClicked: {
                                root._disarmOthers(null)
                                root.nodeSelected(nodeWrap.nodeId)
                            }
                        }
                    }

                    // Line 1: type label (left) and status badge (right).
                    RowLayout {
                        id: headLine
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.leftMargin: 12
                        anchors.rightMargin: 12
                        y: 10
                        height: 22
                        spacing: Theme.sp2

                        Text {
                            Layout.fillWidth: true
                            Layout.alignment: Qt.AlignVCenter
                            text: model.typeLabel
                            elide: Text.ElideRight
                            color: Theme.textSecondary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.weight: Theme.weightSemibold
                        }

                        Badge {
                            Layout.alignment: Qt.AlignVCenter
                            visible: model.isProtected || model.active || model.draft
                            tone: model.active ? "success" : "neutral"
                            icon: model.isProtected ? "lock" : ""
                            text: model.isProtected ? qsTr("Protected")
                                : (model.active ? qsTr("Active") : qsTr("Draft"))
                        }
                    }

                    // Lines 2-3: title and meta. The text fades while the leaf confirm pill is open.
                    Column {
                        id: textCol
                        x: 12
                        y: 38
                        width: nodeWrap.width - 12 - (nodeWrap.hasDelete ? 46 : 12)
                        spacing: 2
                        opacity: nodeWrap.isArmed ? 0 : 1
                        Behavior on opacity { NumberAnimation { duration: Theme.fade(Theme.motion.fast) } }

                        Text {
                            width: textCol.width
                            text: model.title
                            elide: Text.ElideRight
                            color: Theme.textPrimary
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsBody
                            font.weight: Theme.weightSemibold
                        }

                        Text {
                            width: textCol.width
                            text: model.meta
                            elide: Text.ElideRight
                            color: Theme.textMuted
                            font.family: Theme.fontFamily
                            font.pixelSize: Theme.fsCaption
                            font.features: { "tnum": 1 }
                        }
                    }

                    // Leaf: shared two-step inline delete. Confirm bursts the card, then the page deletes it.
                    InlineDeleteButton {
                        id: leafDelete
                        objectName: "lineageLeafDelete"
                        visible: nodeWrap.hasDelete && !model.hasChildren
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        y: 42
                        tooltip: qsTr("Move to trash")
                        enabled: !root.busy
                        onArmedChanged: {
                            if (armed)
                                root._disarmOthers(leafDelete)
                        }
                        onConfirmed: {
                            deleteBurst.burstFrom(nodeWrap, true)
                            root.leafDeleteConfirmed(nodeWrap.nodeId)
                        }
                    }

                    // Card with children: one click asks the page for the cascade confirmation.
                    IconButton {
                        id: cascadeDelete
                        objectName: "lineageCascadeDelete"
                        visible: nodeWrap.hasDelete && model.hasChildren
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        y: 42
                        size: 28
                        icon: "trash"
                        tooltip: qsTr("Move to trash")
                        enabled: !root.busy
                        onHotChanged: {
                            if (hot)
                                root.hoverCascadeId = nodeWrap.nodeId
                            else if (root.hoverCascadeId === nodeWrap.nodeId)
                                root.hoverCascadeId = ""
                        }
                        onClicked: root._requestCascade(nodeWrap.nodeId, model.title)
                    }

                    // Sockets: 8 px, surface fill with a strong border; lit takes primary, cascade danger.
                    Rectangle {
                        id: topSocket
                        visible: model.hasParent
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: -4
                        width: 8
                        height: 8
                        radius: height / 2
                        color: nodeWrap.isCascade ? Theme.danger
                            : (nodeWrap.isLit ? Theme.primary : Theme.bgSurface)
                        border.width: 1
                        border.color: nodeWrap.isCascade ? Theme.danger
                            : (nodeWrap.isLit ? Theme.primary : Theme.borderStrong)
                    }

                    Rectangle {
                        id: bottomSocket
                        visible: model.hasChildren
                        anchors.horizontalCenter: parent.horizontalCenter
                        y: parent.height - 4
                        width: 8
                        height: 8
                        radius: height / 2
                        color: nodeWrap.isCascade ? Theme.danger
                            : (nodeWrap.isLit ? Theme.primary : Theme.bgSurface)
                        border.width: 1
                        border.color: nodeWrap.isCascade ? Theme.danger
                            : (nodeWrap.isLit ? Theme.primary : Theme.borderStrong)
                    }
                }
            }
        }
    }

    // Status pill: an overlay in the top-right corner, never part of the layout, so it changes no size.
    Rectangle {
        id: loadingPill
        objectName: "lineageLoadingPill"
        z: 40
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.topMargin: Theme.sp2
        anchors.rightMargin: Theme.sp2
        height: 28
        width: pillRow.width + 2 * Theme.sp3
        radius: Theme.rSm
        color: Theme.bgSurface
        border.width: 1
        border.color: Theme.borderDefault
        opacity: root.loading ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: Theme.fade(Theme.motion.fast) } }

        Row {
            id: pillRow
            anchors.centerIn: parent
            spacing: Theme.sp2

            MorphCheckLoader {
                anchors.verticalCenter: parent.verticalCenter
                width: 12
                height: 12
                lineWidth: 2
                ringColor: Theme.textSecondary
            }

            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: root.loadingText
                color: Theme.textSecondary
                font.family: Theme.fontFamily
                font.pixelSize: Theme.fsCaption
            }
        }
    }

    // Particle burst above the canvas, so it outlives the removed card.
    DeleteBurst {
        id: deleteBurst
        objectName: "lineageDeleteBurst"
        anchors.fill: parent
        z: 50
    }
}
