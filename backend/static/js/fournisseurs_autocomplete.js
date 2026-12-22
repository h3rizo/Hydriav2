(function (global) {
    'use strict';

    function normalize(value) {
        var text = String(value === null || value === undefined ? '' : value);
        if (text.normalize) {
            text = text.normalize('NFD').replace(/[\u0300-\u036f]/g, '');
        }
        return text.toLowerCase().trim();
    }

    function getFournisseurs() {
        if (Array.isArray(global.FOURNISSEURS)) return global.FOURNISSEURS;
        if (typeof FOURNISSEURS !== 'undefined' && Array.isArray(FOURNISSEURS)) {
            return FOURNISSEURS;
        }
        return [];
    }

    function init(input) {
        if (!input) return;
        if (input._fournisseursAutocomplete) {
            input._fournisseursAutocomplete.refresh();
            return;
        }

        var parent = input.parentElement;
        if (!parent) return;

        input.removeAttribute('list');
        input.setAttribute('autocomplete', 'off');
        input.setAttribute('aria-autocomplete', 'list');
        input.setAttribute('aria-controls', 'fournisseurs-autocomplete');

        var dropdown = document.createElement('div');
        dropdown.id = 'fournisseurs-autocomplete';
        dropdown.setAttribute('role', 'listbox');
        dropdown.style.cssText = 'display:none;position:absolute;top:100%;left:0;right:0;z-index:10000;max-height:16rem;overflow-y:auto;background:Canvas;color:CanvasText;border:1px solid #94a3b8;border-radius:0.5rem;box-shadow:0 10px 25px rgba(0,0,0,.18);';
        if (global.getComputedStyle(parent).position === 'static') {
            parent.style.position = 'relative';
        }
        parent.appendChild(dropdown);

        var state = {
            dropdown: dropdown,
            items: [],
            matches: [],
            activeIndex: -1,
            suppress: false,
            suppressFocus: false
        };
        input._fournisseursAutocomplete = state;

        function updateActive() {
            Array.prototype.forEach.call(dropdown.children, function (row, index) {
                var active = index === state.activeIndex;
                row.style.background = active ? '#cbd5e1' : 'transparent';
                row.setAttribute('aria-selected', active ? 'true' : 'false');
            });
        }

        function selectFournisseur(fournisseur) {
            state.suppress = true;
            input.value = fournisseur.label || fournisseur.nom || '';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
            state.suppress = false;
            state.activeIndex = -1;
            dropdown.style.display = 'none';
            state.suppressFocus = true;
            input.focus();
            state.suppressFocus = false;
        }

        function render() {
            if (state.suppressFocus) return;
            state.items = getFournisseurs();
            var query = normalize(input.value);
            state.matches = state.items.filter(function (fournisseur) {
                var code = fournisseur.idxls === null || fournisseur.idxls === undefined ? '' : String(fournisseur.idxls);
                return !query ||
                    normalize(fournisseur.nom).indexOf(query) !== -1 ||
                    normalize(fournisseur.label).indexOf(query) !== -1 ||
                    code.indexOf(query) !== -1;
            }).slice(0, 50);

            dropdown.innerHTML = '';
            if (!state.matches.length) {
                dropdown.style.display = 'none';
                input.setAttribute('aria-expanded', 'false');
                return;
            }

            state.matches.forEach(function (fournisseur, index) {
                var row = document.createElement('div');
                row.setAttribute('role', 'option');
                row.setAttribute('data-index', String(index));
                row.style.cssText = 'padding:.5rem .75rem;cursor:pointer;border-bottom:1px solid rgba(148,163,184,.25);';

                var title = document.createElement('div');
                title.textContent = fournisseur.nom || fournisseur.label || '';
                title.style.fontWeight = '600';
                row.appendChild(title);

                var meta = document.createElement('div');
                meta.textContent = fournisseur.idxls === null || fournisseur.idxls === undefined ? '' : 'IDXLS ' + fournisseur.idxls;
                meta.style.cssText = 'font-size:.75rem;opacity:.75;';
                row.appendChild(meta);

                row.addEventListener('click', function () {
                    selectFournisseur(fournisseur);
                });
                dropdown.appendChild(row);
            });

            if (state.activeIndex >= state.matches.length) state.activeIndex = -1;
            dropdown.style.display = 'block';
            input.setAttribute('aria-expanded', 'true');
            updateActive();
        }

        state.refresh = function () {
            state.items = getFournisseurs();
            if (document.activeElement === input) render();
        };

        input.addEventListener('input', function () {
            if (state.suppress) return;
            state.activeIndex = -1;
            render();
        });
        input.addEventListener('focus', function () {
            if (!state.suppressFocus) render();
        });
        input.addEventListener('keydown', function (event) {
            if (event.key === 'Escape') {
                dropdown.style.display = 'none';
                input.setAttribute('aria-expanded', 'false');
                return;
            }
            if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                if (dropdown.style.display === 'none') render();
                if (!state.matches.length) return;
                event.preventDefault();
                if (state.activeIndex < 0) {
                    state.activeIndex = event.key === 'ArrowDown' ? 0 : state.matches.length - 1;
                } else {
                    var delta = event.key === 'ArrowDown' ? 1 : -1;
                    state.activeIndex = (state.activeIndex + delta + state.matches.length) % state.matches.length;
                }
                updateActive();
                var activeRow = dropdown.children[state.activeIndex];
                if (activeRow && activeRow.scrollIntoView) activeRow.scrollIntoView({ block: 'nearest' });
            } else if (event.key === 'Enter' && state.activeIndex >= 0 && dropdown.style.display !== 'none') {
                event.preventDefault();
                selectFournisseur(state.matches[state.activeIndex]);
            }
        });
        document.addEventListener('click', function (event) {
            if (!parent.contains(event.target)) {
                dropdown.style.display = 'none';
                input.setAttribute('aria-expanded', 'false');
            }
        });

        state.refresh();
    }

    global.FournisseursAutocomplete = { init: init };
})(window);
