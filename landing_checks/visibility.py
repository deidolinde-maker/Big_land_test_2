"""Read the hit target without disabling overlays or changing page styles."""


def obstruction(locator, *, evidence=None):
    # A wrapped inline link can have its bounding-box centre in unrelated text.
    # Require a hit on EVERY rendered fragment. Buttons retain their centre check.
    result = locator.evaluate("""el => {
        const rects = el.matches('a') ? [...el.getClientRects()].filter(r => r.width && r.height)
                                     : [el.getBoundingClientRect()];
        const blocked = [];
        for (const [i,r] of rects.entries()) {
            const top = document.elementFromPoint(r.left+r.width/2, r.top+r.height/2);
            if (top && el.contains(top)) continue;
            let reason = top ? 'другой элемент' : 'вне окна';
            if (top?.closest('.t886')) reason = 'панель Tilda';
            else for (let node=top; node; node=node.parentElement) {
                if (['fixed','sticky'].includes(getComputedStyle(node).position)) {
                    reason = 'плавающая панель';
                    break;
                }
            }
            blocked.push({fragment:i+1, reason, tag:top?.tagName || null});
        }
        return {fragments:rects.length, blocked_fragments:blocked};
    }""")
    if evidence is not None:
        evidence.update(result)
    if not result["fragments"]:
        return "вне окна"
    blocked = result["blocked_fragments"]
    return blocked[0]["reason"] if blocked else None


def center_in_view(locator):
    locator.evaluate("""el => {
        el.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
        return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))));
    }""")
