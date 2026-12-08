import QtQuick

// Keyed diff of a plain row array (what the view models hand QML) into a ListModel (audit item M4).
// Assigning a new JS array to a Repeater rebuilds every delegate; sync() instead makes the smallest
// change: rows that are gone are marked leaving (or removed), new rows are inserted in place, rows
// that changed order are moved, and rows whose content changed get a new `rev` so only their
// delegates re-read the data. The entries hold only
//   { key: string, leaving: bool, fresh: bool, rev: int }
// rowFor(key) gives the full row object (a leaving row keeps its last data until finishLeave()).
//
// sync(rows, keyField, animate) returns true when the change was applied entry by entry and
// false when it was applied at once (a reset): the first fill, animate === false, a duplicate or
// empty key, or a big change (more than 4 inserts + removals + moves and more than half the rows).
// In an entry-by-entry sync removed rows stay in the model with leaving = true until the view
// calls finishLeave(key); inserted rows carry fresh = true.
ListModel {
    id: model

    // Last row object per key (live rows and rows still leaving).
    property var _rows: ({})
    // Live keys in source order and their source index.
    property var _keys: []
    property var _sourceIndex: ({})
    property var _sig: ({})
    property int _rev: 0
    readonly property int liveCount: _keys.length

    function rowFor(key) {
        const row = _rows[key]
        return row === undefined ? ({}) : row
    }

    // Index of a key in the last synced source array (-1 when gone).
    function indexOfKey(key) {
        const i = _sourceIndex[key]
        return i === undefined ? -1 : i
    }

    function _signature(row) {
        try {
            return JSON.stringify(row)
        } catch (e) {
            return String(Math.random())
        }
    }

    function _reset(rows, keys) {
        clear()
        const map = {}
        const sig = {}
        const index = {}
        for (let i = 0; i < keys.length; i++) {
            map[keys[i]] = rows[i]
            sig[keys[i]] = _signature(rows[i])
            index[keys[i]] = i
            append({ key: keys[i], leaving: false, fresh: false, rev: 0 })
        }
        _rows = map
        _sig = sig
        _sourceIndex = index
        _keys = keys
    }

    function sync(rows, keyField, animate) {
        const src = (rows && rows.length !== undefined) ? rows : []
        const field = keyField || "id"
        const keys = []
        const seen = {}
        let bad = false
        for (let i = 0; i < src.length; i++) {
            const row = src[i]
            const raw = (row && row[field] !== undefined && row[field] !== null) ? String(row[field]) : ""
            if (raw === "" || seen[raw]) bad = true
            seen[raw] = true
            keys.push(raw)
        }
        if (bad || animate === false || _keys.length === 0 || keys.length === 0) {
            _reset(src, keys)
            return false
        }

        // Plan the change on a plain array of model entries first, so a big change can still
        // fall back to a reset before the model is touched.
        const sim = []
        for (let i = 0; i < count; i++) {
            const e = get(i)
            sim.push({ key: e.key, leaving: e.leaving })
        }
        const ops = []
        let changes = 0
        for (let i = 0; i < sim.length; i++) {
            if (!sim[i].leaving && !seen[sim[i].key]) {
                sim[i].leaving = true
                ops.push({ op: "leave", key: sim[i].key })
                changes++
            }
        }
        let pos = 0
        for (let i = 0; i < keys.length; i++) {
            const k = keys[i]
            while (pos < sim.length && sim[pos].leaving && !seen[sim[pos].key]) pos++
            if (pos < sim.length && sim[pos].key === k) {
                if (sim[pos].leaving) { sim[pos].leaving = false; ops.push({ op: "revive", key: k }) }
                pos++
                continue
            }
            let j = -1
            for (let s = pos + 1; s < sim.length; s++) {
                if (sim[s].key === k) { j = s; break }
            }
            if (j >= 0) {
                const moved = sim.splice(j, 1)[0]
                sim.splice(pos, 0, moved)
                ops.push({ op: "move", from: j, to: pos })
                if (moved.leaving) { moved.leaving = false; ops.push({ op: "revive", key: k }) }
                else changes++
            } else {
                sim.splice(pos, 0, { key: k, leaving: false })
                ops.push({ op: "insert", at: pos, key: k })
                changes++
            }
            pos++
        }
        if (changes > 4 && changes > Math.max(_keys.length, keys.length) / 2) {
            _reset(src, keys)
            return false
        }

        // Row data first, so a delegate created by an insert reads its row at once.
        const map = _rows
        const sig = _sig
        const changed = {}
        const index = {}
        for (let i = 0; i < keys.length; i++) {
            const s = _signature(src[i])
            if (map[keys[i]] !== undefined && sig[keys[i]] !== s) changed[keys[i]] = true
            map[keys[i]] = src[i]
            sig[keys[i]] = s
            index[keys[i]] = i
        }
        _sourceIndex = index
        _keys = keys

        for (let n = 0; n < ops.length; n++) {
            const o = ops[n]
            if (o.op === "insert") {
                insert(o.at, { key: o.key, leaving: false, fresh: true, rev: 0 })
            } else if (o.op === "move") {
                move(o.from, o.to, 1)
            } else {
                const at = _find(o.key)
                if (at >= 0) setProperty(at, "leaving", o.op === "leave")
            }
        }
        if (Object.keys(changed).length > 0) {
            _rev += 1
            for (let i = 0; i < count; i++) {
                if (changed[get(i).key]) setProperty(i, "rev", _rev)
            }
        }
        return true
    }

    function _find(key) {
        for (let i = 0; i < count; i++) {
            if (get(i).key === key) return i
        }
        return -1
    }

    // The view calls this when a leaving row has faded and closed.
    function finishLeave(key) {
        const at = _find(key)
        if (at < 0 || !get(at).leaving) return
        remove(at)
        if (_sourceIndex[key] === undefined) {
            delete _rows[key]
            delete _sig[key]
        }
    }
}
