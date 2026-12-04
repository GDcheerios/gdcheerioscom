const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const template = fs.readFileSync(path.join(__dirname, '../templates/osu/match.html'), 'utf8');
const initialMode = template.match(/let showingBestScores = .*;/)[0];
const version = template.match(/let scoreListVersion = .*;/)?.[0] ?? '';
const insertion = template.slice(
    template.indexOf('        function getScore'),
    template.indexOf('        // ws'),
);
const views = template.slice(
    template.search(/        (?:async )?function showRecentPlays/),
    template.indexOf('        async function showTeamPlayers'),
);

function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return { promise, resolve };
}

function createList({ ended = false, objective = 'total_score', data, requests = {}, rendering = {} }) {
    const children = [];
    const panel = {
        children,
        get lastElementChild() { return children.at(-1); },
        replaceChildren: () => children.splice(0),
        querySelectorAll: () => [...children],
        appendChild: element => panel.insertBefore(element, null),
        insertBefore(element, before) {
            element.parentNode = panel;
            children.splice(before ? children.indexOf(before) : children.length, 0, element);
        },
    };
    const tabs = { recentPlaysEl: { style: {} }, bestPlaysEl: { style: {} } };
    const context = vm.createContext({
        console: { log() {}, error(...args) { assert.fail(args.join(' ')); } },
        scores: new Map(),
        scoresDiv: panel,
        scoreLimit: 6,
        matchObjective: objective,
        matchId: 1,
        buildApiUrl: url => url,
        fetch: async url => {
            const type = url.includes('/best?') ? 'best' : 'recent';
            const ids = await requests[type];
            return { ok: true, json: async () => ids };
        },
        document: { getElementById: id => tabs[id] ?? panel },
        ScoreCard: class {
            constructor(id) { this.id = String(id); }
            async fetchScoreInfo() { Object.assign(this, data[this.id]); }
            async render() {
                if (rendering[this.id]) await rendering[this.id];
                this.element = {
                    id: Number(this.id),
                    dataset: {},
                    style: {},
                    remove() {
                        children.splice(children.indexOf(this), 1);
                        this.parentNode = null;
                    },
                    addEventListener() {},
                };
                return this.element;
            }
        },
    });
    vm.runInContext(
        initialMode.replace('{{ match.ended | tojson }}', JSON.stringify(ended)) + version + insertion + views,
        context,
    );
    return {
        add: (id, listVersion) => context.addScore(id, listVersion),
        ids: () => children.map(element => element.id),
        best: () => context.showBestPlays(),
        recent: () => context.showRecentPlays(),
    };
}

const data = {
    1: { pp: '90.5', score: '1000', accuracy: 0.97, submitted_at: 'Wed, 02 Dec 2026 10:00:00 GMT' },
    2: { pp: '100.5', score: '900', accuracy: 0.99, submitted_at: 'Tue, 01 Dec 2026 10:00:00 GMT' },
    3: { pp: null, score: '800', accuracy: 0.98, submitted_at: 'Thu, 03 Dec 2026 10:00:00 GMT' },
};

for (const objective of ['pp', 'total_score', 'ranked_score', 'accuracy', 'playcount', 'reconstructed_pp']) {
    test(`Best Plays uses the same ranking as the API for ${objective}`, async () => {
        const list = createList({ ended: true, objective, data });
        for (const id of [3, 2, 1]) await list.add(id, 0);
        const expected = objective === 'reconstructed_pp' ? [2, 1, 3] : [1, 2, 3];
        assert.deepEqual(list.ids(), expected);
    });
}

test('Recent Plays sorts by date, including across day names', async () => {
    const list = createList({ data });
    for (const id of [1, 2, 3]) await list.add(id, 0);
    assert.deepEqual(list.ids(), [3, 1, 2]);
});

test('a late Recent Plays request cannot populate Best Plays', async () => {
    const recent = deferred();
    const list = createList({ data, requests: { recent: recent.promise, best: [[1], [2]] } });
    const pending = list.recent();
    await list.best();
    recent.resolve([[3]]);
    await pending;
    assert.deepEqual(list.ids(), [1, 2]);
});

test('a card already rendering cannot cross into a newly selected list', async () => {
    const render = deferred();
    const list = createList({ data, requests: { best: [[1]] }, rendering: { 3: render.promise } });
    const pending = list.add([3], 0);
    await Promise.resolve();
    await list.best();
    render.resolve();
    await pending;
    assert.deepEqual(list.ids(), [1]);
});

test('live events and API rows with the same score ID produce one card', async () => {
    const list = createList({ data, requests: { best: [[1], [2]] } });
    await list.best();
    await list.add(1);
    assert.deepEqual(list.ids(), [1, 2]);
});

test('only the highest six cards are visible, even without animation events', async () => {
    const many = Object.fromEntries(Array.from({ length: 10 }, (_, i) => [i + 1, { score: i + 1 }]));
    const list = createList({ ended: true, data: many });
    await Promise.all(Object.keys(many).map(id => list.add(id, 0)));
    assert.deepEqual(list.ids(), [10, 9, 8, 7, 6, 5]);
});
