// Tableau de bord : état des votes et compte à rebours, mis à jour sans recharger la page.
(function () {
    var REFRESH_MS = 5000;
    var LABELS = {
        voting: ['Vote en cours', 'badge-info'],
        error: ['Erreur', 'badge-error'],
        blocked: ['Abandonné', 'badge-waiting'],
        cooldown: ['Cooldown', 'badge-cooldown'],
        ok: ['OK', 'badge-ok'],
        waiting: ['En attente', 'badge-waiting']
    };

    var status = JSON.parse(document.getElementById('initial-status').textContent);
    var initialState = status.state;

    // textContent partout : un pseudo ou un message d'erreur n'est jamais lu comme du HTML
    function cell(row, text, className) {
        var td = row.insertCell();
        td.textContent = text;
        if (className) { td.className = className; }
        return td;
    }

    function formatDelay(ms) {
        var seconds = Math.max(0, Math.round(ms / 1000));
        var h = Math.floor(seconds / 3600);
        var m = Math.floor(seconds % 3600 / 60);
        var s = seconds % 60;
        if (h > 0) { return h + ' h ' + String(m).padStart(2, '0'); }
        if (m > 0) { return m + ' min ' + String(s).padStart(2, '0'); }
        return s + ' s';
    }

    function renderTable() {
        var body = document.createElement('tbody');
        body.id = 'vote-table-body';
        status.accounts.forEach(function (entry) {
            var row = body.insertRow();
            cell(row, entry.pseudo, 'strong');
            cell(row, entry.site);

            var label = LABELS[entry.status] || LABELS.waiting;
            var badge = document.createElement('span');
            badge.className = 'badge ' + label[1];
            badge.textContent = label[0];
            var statusCell = cell(row, '');
            statusCell.appendChild(badge);
            if (entry.last_error && (entry.status === 'error' || entry.status === 'blocked')) {
                var detail = document.createElement('small');
                detail.className = 'error-text';
                detail.textContent = entry.last_error;
                statusCell.appendChild(detail);
            }

            var next = cell(row, '-');
            if (entry.next_run_ms) {
                next.dataset.nextRun = entry.next_run_ms;
                next.dataset.time = entry.next_run;
            }
            cell(row, entry.last_vote_time || '-');
            cell(row, entry.votes_today);
            cell(row, entry.votes_total);
            cell(row, entry.consecutive_failures, entry.consecutive_failures > 0 ? 'text-danger' : '');
        });
        document.getElementById('vote-table-body').replaceWith(body);

        var hasRows = status.accounts.length > 0;
        document.getElementById('vote-table').hidden = !hasRows;
        document.getElementById('empty-message').hidden = hasRows;
    }

    function renderCountdowns() {
        var now = Date.now();
        document.querySelectorAll('[data-next-run]').forEach(function (td) {
            td.textContent = td.dataset.time + ' (' + formatDelay(td.dataset.nextRun - now) + ')';
        });

        var voting = status.accounts.some(function (e) { return e.status === 'voting'; });
        var times = status.accounts.map(function (e) { return e.next_run_ms; }).filter(Boolean);
        var next = '-';
        if (voting) {
            next = 'En cours';
        } else if (times.length > 0) {
            next = formatDelay(Math.min.apply(null, times) - now);
        }
        document.getElementById('stat-next').textContent = next;
    }

    function render() {
        document.getElementById('stat-today').textContent = status.votes_today;
        document.getElementById('stat-total').textContent = status.votes_total;
        document.getElementById('stat-failures').textContent = status.total_failures;
        renderTable();
        renderCountdowns();
    }

    function refresh() {
        // Onglet caché : inutile de demander, la mise à jour se fait au retour
        if (document.hidden) { return; }
        fetch('/api/status')
            .then(function (response) {
                if (!response.ok) { throw new Error(response.status); }
                return response.json();
            })
            .then(function (data) {
                document.getElementById('connection-lost').hidden = true;
                if (data.state !== initialState) {
                    location.reload();
                    return;
                }
                status = data;
                render();
            })
            .catch(function () {
                document.getElementById('connection-lost').hidden = false;
            });
    }

    render();
    setInterval(renderCountdowns, 1000);
    setInterval(refresh, REFRESH_MS);
    document.addEventListener('visibilitychange', refresh);
})();
