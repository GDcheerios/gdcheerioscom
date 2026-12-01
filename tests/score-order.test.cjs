const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const template = fs.readFileSync(path.join(__dirname, '../templates/osu/match.html'), 'utf8');
const initialMode = template.match(/let showingBestScores = .*;/)[0];
const scoreFunctions = template.slice(
    template.indexOf('        function getScoreObjectiveValue('),
    template.indexOf('        // ws'),
);

function createList(ended, objective, data) {
    const children = [];
    const scoresEl = {
        querySelectorAll: () => [...children],
        appendChild: element => children.push(element),
        insertBefore: (element, before) => children.splice(children.indexOf(before), 0, element),
    };
    const context = vm.createContext({
        console: { log() {} },
        scores: new Map(),
        scoreLimit: 6,
        matchObjective: objective,
        document: { getElementById: () => scoresEl },
        ScoreCard: class {
            constructor(id) { this.id = id; }
            async fetchScoreInfo() { Object.assign(this, data[this.id]); }
            async render() {
                this.element = { id: this.id, style: {} };
                return this.element;
            }
        },
    });
    vm.runInContext(initialMode.replace('{{ match.ended | tojson }}', JSON.stringify(ended)) + scoreFunctions, context);
    return {
        add: id => context.addScore(id),
        ids: () => children.map(element => element.id),
        best: value => vm.runInContext(`showingBestScores = ${value}`, context),
    };
}

const data = {
    1: { pp: 100, score: 1000, accuracy: 0.99, submitted_at: 1 },
    2: { pp: 90, score: 900, accuracy: 0.98, submitted_at: 3 },
    3: { pp: 80, score: 800, accuracy: 0.97, submitted_at: 2 },
};

for (const objective of ['pp', 'reconstructed_pp', 'total_score', 'ranked_score', 'accuracy']) {
    test(`ended match keeps ${objective} descending after every insertion`, async () => {
        const list = createList(true, objective, data);
        await list.add(2);
        await list.add(1);
        assert.deepEqual(list.ids(), [1, 2]);
        await list.add(3);
        assert.deepEqual(list.ids(), [1, 2, 3]);
    });
}

test('active match defaults to recent plays', async () => {
    const list = createList(false, 'pp', data);
    for (const id of [1, 2, 3]) await list.add(id);
    assert.deepEqual(list.ids(), [2, 3, 1]);
});

test('selecting Best Plays uses numeric order for API string values', async () => {
    const list = createList(false, 'pp', {
        1: { pp: '100.5' }, 2: { pp: '90.5' }, 3: { pp: null },
    });
    list.best(true);
    await Promise.all([2, 1, 3].map(id => list.add(id)));
    assert.deepEqual(list.ids(), [1, 2, 3]);
});
