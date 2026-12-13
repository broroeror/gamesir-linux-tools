import QtQuick

// Spacer for a Row: takes whatever width the row's other visible items leave, so
// the items after it sit flush with the right edge however long the labels before
// it are (translations run longer than English). A spacer with a fixed
// `parent.width - N` only lines up for the label lengths N was tuned to.
Item {
    id: fill
    height: 1
    width: {
        const row = parent
        if (!row)
            return 0
        let used = 0, shown = 1          // count this spacer as one laid-out item
        for (let i = 0; i < row.children.length; ++i) {
            const c = row.children[i]
            if (c === fill || !c.visible || c.width <= 0 || c.height <= 0)
                continue                 // Row skips hidden and zero-sized items
            used += c.width
            ++shown
        }
        return Math.max(0, row.width - used - (row.spacing || 0) * (shown - 1))
    }
}
