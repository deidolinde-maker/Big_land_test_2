"""Read the hit target without disabling overlays or changing page styles."""


def obstruction(locator):
    return locator.evaluate("""el => {
        const r = el.getBoundingClientRect();
        const top = document.elementFromPoint(r.left+r.width/2, r.top+r.height/2);
        if (!top) return 'вне окна';
        if (el.contains(top)) return null;
        if (top.closest('.t886')) return 'панель Tilda';
        for (let node=top; node; node=node.parentElement) {
            if (['fixed','sticky'].includes(getComputedStyle(node).position))
                return 'плавающая панель';
        }
        return 'другой элемент';
    }""")


def center_in_view(locator):
    locator.evaluate("""el => {
        el.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
        return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))));
    }""")
