/**
 * Match Simulator — JavaScript
 * ==============================
 * Client-side wizard state machine for the Match Simulator feature.
 * Manages: difficulty/formation selection, pitch rendering, player
 * picker modal, bench assignment, API calls (validate + simulate),
 * squad reveal, match animation, and result screen rendering.
 */

document.addEventListener('DOMContentLoaded', () => {
    const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

    // ============================================================
    // TIMING CONFIGURATION (Feature 1 — tunable constants)
    // ============================================================
    const MATCH_TIMING = {
        KICKOFF:      700,   // ms — "⚽ Kickoff" display
        FIRST_HALF:   800,   // ms — "First Half" display (goals shown here)
        HALF_TIME:    600,   // ms — "🔄 Half-Time" display
        SECOND_HALF:  800,   // ms — "Second Half" display (goals shown here)
        FULL_TIME:    700,   // ms — "🏁 Full-Time" display
        STAGE_GAP:    200,   // ms — fade-out gap between stages
        POST_FINAL:   400,   // ms — pause after full-time before result
        EVENT_STAGGER: 350,  // ms — delay between individual goal events
    };
    // Total: ~3.5–4.5s depending on goal count (vs ~2.5s previously)

    // ============================================================
    // RATING COLOR MAPPING (Feature 5 — single source of truth)
    // ============================================================
    const RATING_COLORS = {
        gold:  'rating-gold',
        green: 'rating-green',
        blue:  'rating-blue',
        gray:  'rating-gray',
        red:   'rating-red',
    };

    /**
     * Generate a color-coded rating badge HTML string.
     * Single reusable helper — used by MOTM, result ratings, etc.
     */
    function getRatingBadgeHtml(rating, ratingColor) {
        const colorClass = RATING_COLORS[ratingColor] || 'rating-gray';
        return `<span class="match-rating-badge ${colorClass}">${rating.toFixed(1)}</span>`;
    }

    // ============================================================
    // DATA (injected from template)
    // ============================================================
    const allPlayers = window.MSIM_PLAYERS || [];
    const formations = window.MSIM_FORMATIONS || {};
    const positionCompatibility = window.MSIM_POSITION_COMPATIBILITY || {};

    // ============================================================
    // STATE
    // ============================================================
    let selectedDifficulty = 'normal';
    let selectedFormation = '4-3-3';
    let startingXI = {};       // { slotIndex: playerObj }
    let bench = {};            // { benchIndex: playerObj }
    let pickerTarget = null;   // { type: 'xi'|'bench', index: number, position: string, category: string }
    let storedSimData = null;  // Holds simulate API response for staged reveal

    // Saved Squads state
    let loadedSquadId = null;       // ID of currently loaded saved squad (null = new squad)
    let loadedSquadName = '';       // Name of currently loaded saved squad
    let pendingDeleteId = null;     // ID of squad pending delete confirmation
    let pendingDeleteName = '';     // Name of squad pending delete confirmation
    let saveMode = 'new';           // 'new' or 'update'

    // Set of player IDs already selected (Starting XI + bench)
    function getUsedPlayerIds() {
        const ids = new Set();
        Object.values(startingXI).forEach(p => ids.add(p.id));
        Object.values(bench).forEach(p => ids.add(p.id));
        return ids;
    }

    // Position category mapping (mirrors backend)
    const POSITION_CATEGORIES = {
        'GK': 'GK', 'CB': 'DEF', 'LB': 'DEF', 'RB': 'DEF', 'LWB': 'DEF', 'RWB': 'DEF',
        'CDM': 'MID', 'CM': 'MID', 'CAM': 'MID', 'LM': 'MID', 'RM': 'MID',
        'LW': 'ATT', 'RW': 'ATT', 'ST': 'ATT', 'CF': 'ATT',
    };
    const CATEGORY_POSITIONS = {
        'GK': ['GK'],
        'DEF': ['CB', 'LB', 'RB', 'LWB', 'RWB'],
        'MID': ['CDM', 'CM', 'CAM', 'LM', 'RM'],
        'ATT': ['LW', 'RW', 'ST', 'CF'],
    };

    function getCategory(pos) {
        return POSITION_CATEGORIES[pos] || 'MID';
    }

    /**
     * Parse all positions for a player (primary + secondary).
     * Handles comma-separated secondary positions like "CM,RM".
     */
    function getPlayerPositions(player) {
        const positions = [];
        if (player.primary_position) {
            positions.push(player.primary_position.trim());
        }
        if (player.secondary_position) {
            player.secondary_position.split(',').forEach(p => {
                const clean = p.trim();
                if (clean && !positions.includes(clean)) {
                    positions.push(clean);
                }
            });
        }
        return positions;
    }

    /**
     * Get compatible positions for a given slot position from central map.
     */
    function getCompatiblePositions(pos) {
        if (!pos) return [];
        const posClean = pos.trim();
        return positionCompatibility[posClean] || [posClean];
    }

    /**
     * Check if a player is compatible with a required slot position.
     */
    function isPlayerCompatible(player, requiredPos) {
        const playerPos = getPlayerPositions(player);
        const compatible = getCompatiblePositions(requiredPos);
        return playerPos.some(p => compatible.includes(p));
    }

    /**
     * Calculate position match priority for sorting:
     * 1. Primary position matches requested slot exactly.
     * 2. Secondary position matches requested slot exactly.
     * 3. Compatible position matches requested slot (Primary or Secondary in compatible list).
     * 4. Otherwise.
     */
    function getMatchPriority(player, reqPos) {
        if (!reqPos) return 1;
        const reqClean = reqPos.trim();
        const primary = player.primary_position ? player.primary_position.trim() : '';
        const secondaryList = player.secondary_position
            ? player.secondary_position.split(',').map(s => s.trim())
            : [];

        if (primary === reqClean) {
            return 1;
        }
        if (secondaryList.includes(reqClean)) {
            return 2;
        }

        const compatible = getCompatiblePositions(reqClean);
        const allPos = [primary, ...secondaryList];
        if (allPos.some(p => compatible.includes(p))) {
            return 3;
        }
        return 4;
    }

    // ============================================================
    // DOM ELEMENTS
    // ============================================================
    const stepSetup = document.getElementById('step-setup');
    const stepSquad = document.getElementById('step-squad');
    const stepSquadReveal = document.getElementById('step-squad-reveal');
    const stepAnimation = document.getElementById('step-animation');
    const stepResult = document.getElementById('step-result');
    const stepSavedSquads = document.getElementById('step-saved-squads');

    const difficultyCards = document.querySelectorAll('.difficulty-card');
    const formationBtns = document.getElementById('formation-buttons');
    const btnStartBuilding = document.getElementById('btn-start-building');
    const btnBackSetup = document.getElementById('btn-back-setup');
    const btnSimulate = document.getElementById('btn-simulate');
    const btnKickOff = document.getElementById('btn-kick-off');
    const btnPlayAgain = document.getElementById('btn-play-again');
    const btnOpenSavedSquads = document.getElementById('btn-open-saved-squads');
    const btnBackFromSaved = document.getElementById('btn-back-from-saved');
    const btnBuildNewFromGallery = document.getElementById('btn-build-new-from-gallery');
    const btnSaveSquad = document.getElementById('btn-save-squad');

    const formationLabel = document.getElementById('formation-label');
    const squadCounter = document.getElementById('squad-counter');
    const pitchSlots = document.getElementById('pitch-slots');
    const validationErrors = document.getElementById('validation-errors');
    const validationErrorList = document.getElementById('validation-error-list');
    const savedSquadsGrid = document.getElementById('saved-squads-grid');
    const savedSquadsCount = document.getElementById('saved-squads-count');

    // Picker modal
    const pickerModal = document.getElementById('picker-modal');
    const pickerOverlay = document.getElementById('picker-overlay');
    const pickerContent = document.getElementById('picker-content');
    const pickerClose = document.getElementById('picker-close');
    const pickerSearch = document.getElementById('picker-search');
    const pickerFilterNat = document.getElementById('picker-filter-nationality');
    const pickerFilterPos = document.getElementById('picker-filter-position');
    const pickerGrid = document.getElementById('picker-grid');
    const pickerSlotLabel = document.getElementById('picker-slot-label');

    // Save squad modal
    const saveSquadModal = document.getElementById('save-squad-modal');
    const saveSquadOverlay = document.getElementById('save-squad-overlay');
    const saveSquadContent = document.getElementById('save-squad-content');
    const saveSquadNameInput = document.getElementById('save-squad-name-input');
    const saveSquadCancel = document.getElementById('save-squad-cancel');
    const saveSquadConfirm = document.getElementById('save-squad-confirm');
    const saveSquadError = document.getElementById('save-squad-error');
    const saveSquadTitle = document.getElementById('save-squad-title');
    const saveSquadSubtitle = document.getElementById('save-squad-subtitle');

    // Delete squad modal
    const deleteSquadModal = document.getElementById('delete-squad-modal');
    const deleteSquadOverlay = document.getElementById('delete-squad-overlay');
    const deleteSquadContent = document.getElementById('delete-squad-content');
    const deleteSquadName = document.getElementById('delete-squad-name');
    const deleteSquadCancel = document.getElementById('delete-squad-cancel');
    const deleteSquadConfirm = document.getElementById('delete-squad-confirm');

    // Animation
    const animStage = document.getElementById('anim-stage');
    const animEvents = document.getElementById('anim-events');

    // Flag helper
    function flagImgHtml(nationality, size = 16) {
        const flags = window.COUNTRY_FLAGS || {};
        const code = flags[nationality];
        if (!code) return '';
        const h = Math.round(size * 0.75);
        return `<img src="https://flagcdn.com/${code}.svg" alt="" width="${size}" height="${h}" style="display:inline-block;vertical-align:middle;border-radius:2px;" loading="lazy">`;
    }


    // ============================================================
    // REUSABLE CARD HELPERS
    // ============================================================

    /**
     * Generate read-only player card HTML for Squad Reveal and Result screen.
     * Reuses the exact same visual structure as the existing player cards.
     */
    function renderReadOnlyCard(player, options = {}) {
        const { showFlag = false, size = 'sm' } = options;
        const widthClass = size === 'md'
            ? 'w-[72px] sm:w-[95px] lg:w-[108px]'
            : 'w-[60px] sm:w-[78px] lg:w-[90px]';

        return `
        <div class="group ${widthClass}">
            <div class="relative overflow-hidden rounded-xl bg-gray-100 dark:bg-navy-900 border border-white/15 transition-all duration-300">
                <div class="aspect-[3/4] player-card-img">
                    <img src="${player.frame_image_url}" alt="" class="frame-layer"
                         onerror="this.src=window.DEFAULT_FRAME_IMAGE_URL">
                    <img src="${player.player_image_url}" alt="${player.name}" class="player-layer"
                         onerror="this.src=window.DEFAULT_PLAYER_IMAGE_URL" loading="lazy">
                </div>
                <div class="p-1 sm:p-1.5 bg-navy-950/60 backdrop-blur-sm">
                    <h3 class="font-bold text-white text-[9px] sm:text-[10px] truncate">${player.name}</h3>
                    <div class="flex items-center justify-between mt-0.5">
                        <span class="inline-block px-1 py-0.5 rounded-full text-[8px] font-semibold bg-white/10 text-white/80">${player.primary_position}</span>
                        <span class="text-[8px] font-bold text-gold-400">${player.overall}</span>
                    </div>
                    ${showFlag ? `<div class="text-[7px] text-white/50 mt-0.5 truncate">${flagImgHtml(player.nationality, 8)} ${player.nationality}</div>` : ''}
                </div>
            </div>
        </div>`;
    }

    /**
     * Render a read-only bench card (slightly different styling — no pitch bg).
     */
    function renderReadOnlyBenchCard(player) {
        return `
        <div class="group">
            <div class="relative overflow-hidden rounded-xl bg-gray-50 dark:bg-navy-900 border border-gray-200/50 dark:border-navy-800/50 transition-all duration-300">
                <div class="aspect-[3/4] player-card-img">
                    <img src="${player.frame_image_url}" alt="" class="frame-layer"
                         onerror="this.src=window.DEFAULT_FRAME_IMAGE_URL">
                    <img src="${player.player_image_url}" alt="${player.name}" class="player-layer"
                         onerror="this.src=window.DEFAULT_PLAYER_IMAGE_URL" loading="lazy">
                </div>
                <div class="p-1 sm:p-1.5">
                    <h3 class="font-bold text-navy-900 dark:text-white text-[9px] sm:text-[10px] truncate">${player.name}</h3>
                    <div class="flex items-center justify-between mt-0.5">
                        <span class="inline-block px-1 py-0.5 rounded-full text-[8px] font-semibold bg-navy-100 dark:bg-navy-800 text-navy-700 dark:text-navy-200">${player.primary_position}</span>
                        <span class="text-[8px] font-bold text-gold-500">${player.overall}</span>
                    </div>
                    <div class="text-[7px] text-gray-400 dark:text-gray-500 mt-0.5 truncate">${flagImgHtml(player.nationality, 8)} ${player.nationality}</div>
                </div>
            </div>
        </div>`;
    }


    // ============================================================
    // 1. DIFFICULTY SELECTION
    // ============================================================
    difficultyCards.forEach(card => {
        card.addEventListener('click', () => {
            selectedDifficulty = card.dataset.difficulty;
            difficultyCards.forEach(c => {
                c.classList.remove('ring-2', 'ring-gold-500/30', 'border-gold-500/40', 'dark:border-gold-500/30', 'bg-gold-50/50', 'dark:bg-gold-500/5');
                c.classList.add('border-gray-200/50', 'dark:border-navy-800/50', 'bg-white', 'dark:bg-navy-900');
            });
            card.classList.remove('border-gray-200/50', 'dark:border-navy-800/50', 'bg-white', 'dark:bg-navy-900');
            card.classList.add('ring-2', 'ring-gold-500/30', 'border-gold-500/40', 'dark:border-gold-500/30', 'bg-gold-50/50', 'dark:bg-gold-500/5');
        });
    });


    // ============================================================
    // 2. FORMATION SELECTION
    // ============================================================
    function renderFormationButtons() {
        const names = Object.keys(formations);
        formationBtns.innerHTML = names.map(name => `
            <button data-formation="${name}"
                class="formation-btn px-4 sm:px-5 py-2 sm:py-2.5 rounded-xl text-xs sm:text-sm font-bold uppercase tracking-wider transition-all duration-300 cursor-pointer
                ${name === selectedFormation
                    ? 'bg-gold-500 text-navy-950 shadow-lg shadow-gold-500/20'
                    : 'bg-white dark:bg-navy-900 text-navy-600 dark:text-gray-300 border border-gray-200 dark:border-navy-800 hover:border-gold-500/30'
                }">${name}</button>
        `).join('');

        formationBtns.querySelectorAll('.formation-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                const newFormation = btn.dataset.formation;
                if (newFormation !== selectedFormation) {
                    // Unassign players in slots that may no longer exist
                    const newSlots = formations[newFormation];
                    const newSlotCount = newSlots ? newSlots.length : 11;
                    const toRemove = [];
                    for (const idx in startingXI) {
                        if (parseInt(idx) >= newSlotCount) {
                            toRemove.push(parseInt(idx));
                        }
                    }
                    toRemove.forEach(idx => delete startingXI[idx]);

                    selectedFormation = newFormation;
                    renderFormationButtons();
                    renderPitch();
                    updateSquadCounter();
                }
            });
        });
    }
    renderFormationButtons();


    // ============================================================
    // 3. PITCH RENDERING
    // ============================================================
    function renderPitch() {
        const slots = formations[selectedFormation];
        if (!slots) return;

        // Group slots by row
        const rows = {};
        slots.forEach((slot, idx) => {
            const row = slot.formation_row;
            if (!rows[row]) rows[row] = [];
            rows[row].push({ ...slot, slotIndex: idx });
        });

        // Sort row keys ascending (row 1 = top)
        const sortedRows = Object.keys(rows).sort((a, b) => a - b);

        pitchSlots.innerHTML = sortedRows.map(rowKey => {
            const rowSlots = rows[rowKey].sort((a, b) => a.formation_order - b.formation_order);
            const gapClass = rowSlots.length <= 2 ? 'gap-4 sm:gap-8 lg:gap-12'
                : rowSlots.length <= 3 ? 'gap-3 sm:gap-6 lg:gap-10'
                : rowSlots.length === 4 ? 'gap-2.5 sm:gap-5 lg:gap-8'
                : 'gap-2 sm:gap-4 lg:gap-6';

            return `<div class="flex justify-center ${gapClass}">
                ${rowSlots.map(slot => renderSlot(slot)).join('')}
            </div>`;
        }).join('');
    }

    function renderSlot(slot) {
        const player = startingXI[slot.slotIndex];
        const widthClass = slot.position === 'GK' ? 'w-[72px] sm:w-[95px] lg:w-[108px]' : 'w-[68px] sm:w-[88px] lg:w-[100px]';

        if (player) {
            return `
            <div class="match-sim-slot filled group ${widthClass}" data-slot="${slot.slotIndex}">
                <div class="relative overflow-hidden rounded-xl bg-gray-100 dark:bg-navy-900 border border-white/15 hover:border-gold-500/40 transition-all duration-300 hover:shadow-xl hover:shadow-gold-500/10 cursor-pointer"
                     onclick="window.MSim.onSlotClick(${slot.slotIndex}, '${slot.position}')">
                    <div class="aspect-[3/4] player-card-img">
                        <img src="${player.frame_image_url}" alt="" class="frame-layer"
                             onerror="this.src=window.DEFAULT_FRAME_IMAGE_URL">
                        <img src="${player.player_image_url}" alt="${player.name}" class="player-layer"
                             onerror="this.src=window.DEFAULT_PLAYER_IMAGE_URL" loading="lazy">
                    </div>
                    <div class="p-1.5 sm:p-2 bg-navy-950/60 backdrop-blur-sm">
                        <h3 class="font-bold text-white text-[10px] sm:text-xs truncate">${player.name}</h3>
                        <div class="flex items-center justify-between mt-0.5">
                            <span class="inline-block px-1.5 py-0.5 rounded-full text-[9px] font-semibold bg-white/10 text-white/80">${slot.position}</span>
                            <span class="text-[9px] font-bold text-gold-400">${player.overall}</span>
                        </div>
                    </div>
                </div>
                <button class="absolute -top-1 -right-1 w-5 h-5 rounded-full bg-accent-500 hover:bg-accent-600 text-white flex items-center justify-center text-[10px] font-bold z-30 opacity-0 group-hover:opacity-100 transition-opacity cursor-pointer"
                        onclick="event.stopPropagation(); window.MSim.removeXIPlayer(${slot.slotIndex})">✕</button>
            </div>`;
        } else {
            const isGK = slot.position === 'GK';
            return `
            <div class="match-sim-slot empty ${widthClass}" data-slot="${slot.slotIndex}"
                 onclick="window.MSim.onSlotClick(${slot.slotIndex}, '${slot.position}')">
                <div class="match-sim-slot-empty cursor-pointer ${isGK ? 'border-gold-500/25' : ''}">
                    <div class="aspect-[3/4] flex flex-col items-center justify-center">
                        <span class="text-xs sm:text-sm font-bold text-white/40">${slot.position}</span>
                        <span class="text-[9px] text-white/25 mt-1">+</span>
                    </div>
                </div>
            </div>`;
        }
    }

    renderPitch();


    // ============================================================
    // 4. BENCH RENDERING
    // ============================================================
    function renderBench() {
        const benchSlotEls = document.querySelectorAll('.match-sim-bench-slot');
        benchSlotEls.forEach(el => {
            const idx = parseInt(el.dataset.benchIndex);
            const cat = el.dataset.benchCategory;
            const player = bench[idx];

            if (player) {
                el.innerHTML = `
                <div class="relative group">
                    <div class="relative overflow-hidden rounded-xl bg-gray-100 dark:bg-navy-900 border border-gray-200/50 dark:border-navy-800/50 hover:border-gold-500/30 transition-all duration-300 cursor-pointer"
                         onclick="window.MSim.openBenchPicker(${idx}, '${cat}')">
                        <div class="aspect-[3/4] player-card-img">
                            <img src="${player.frame_image_url}" alt="" class="frame-layer"
                                 onerror="this.src=window.DEFAULT_FRAME_IMAGE_URL">
                            <img src="${player.player_image_url}" alt="${player.name}" class="player-layer"
                                 onerror="this.src=window.DEFAULT_PLAYER_IMAGE_URL" loading="lazy">
                        </div>
                        <div class="p-1.5 sm:p-2">
                            <h3 class="font-bold text-navy-900 dark:text-white text-[10px] sm:text-xs truncate">${player.name}</h3>
                            <div class="flex items-center justify-between mt-0.5">
                                <span class="inline-block px-1.5 py-0.5 rounded-full text-[9px] font-semibold bg-navy-100 dark:bg-navy-800 text-navy-700 dark:text-navy-200">${player.primary_position}</span>
                                <span class="text-[9px] font-bold text-gold-500">${player.overall}</span>
                            </div>
                        </div>
                    </div>
                    <button class="absolute -top-1 -right-1 w-5 h-5 rounded-full bg-accent-500 hover:bg-accent-600 text-white flex items-center justify-center text-[10px] font-bold z-30 opacity-0 group-hover:opacity-100 transition-opacity cursor-pointer"
                            onclick="event.stopPropagation(); window.MSim.removeBenchPlayer(${idx})">✕</button>
                </div>`;
            } else {
                el.innerHTML = `
                <div class="match-sim-bench-empty cursor-pointer" onclick="window.MSim.openBenchPicker(${idx}, '${cat}')">
                    <span class="text-xs font-bold text-white/50">${cat}</span>
                    <span class="text-[10px] text-white/30 mt-0.5">Tap to add</span>
                </div>`;
            }
        });
    }


    // ============================================================
    // 5. SQUAD COUNTER + VALIDATION
    // ============================================================
    function updateSquadCounter() {
        const xiCount = Object.keys(startingXI).length;
        const benchCount = Object.keys(bench).length;
        const isComplete = xiCount === 11 && benchCount === 7;
        if (squadCounter) {
            squadCounter.textContent = `${xiCount}/11 Starting · ${benchCount}/7 Bench`;
        }
        if (btnSimulate) {
            btnSimulate.disabled = !isComplete;
        }
        if (btnSaveSquad) {
            btnSaveSquad.disabled = !isComplete;
        }
    }
    updateSquadCounter();


    // ============================================================
    // 6. PLAYER PICKER MODAL
    // ============================================================
    function openPicker(type, index, position, category) {
        pickerTarget = { type, index, position, category };
        if (pickerSlotLabel) {
            pickerSlotLabel.textContent = type === 'xi' ? `— ${position}` : `— ${category}`;
        }

        // Pre-set position filter for convenience
        if (pickerFilterPos) {
            if (type === 'xi' && position) {
                pickerFilterPos.value = position;
            } else if (type === 'bench' && category) {
                // For bench, pre-filter to category positions
                const catPositions = CATEGORY_POSITIONS[category] || [];
                if (catPositions.length === 1) {
                    pickerFilterPos.value = catPositions[0];
                } else {
                    pickerFilterPos.value = '';
                }
            }
        }

        renderPickerGrid();
        showPickerModal();
    }

    function renderPickerGrid() {
        const usedIds = getUsedPlayerIds();
        let filtered = allPlayers.filter(p => !usedIds.has(p.id));

        // Apply search
        const q = (pickerSearch?.value || '').toLowerCase().trim();
        if (q) {
            filtered = filtered.filter(p =>
                p.name.toLowerCase().includes(q) ||
                p.nationality.toLowerCase().includes(q) ||
                p.primary_position.toLowerCase().includes(q) ||
                (p.secondary_position && p.secondary_position.toLowerCase().includes(q))
            );
        }

        // Apply nationality filter
        const nat = pickerFilterNat?.value || '';
        if (nat) {
            filtered = filtered.filter(p => p.nationality === nat);
        }

        // Apply position compatibility filter
        const pos = pickerFilterPos?.value || '';
        if (pos) {
            filtered = filtered.filter(p => isPlayerCompatible(p, pos));
        } else if (pickerTarget?.type === 'bench' && pickerTarget.category) {
            // For bench slots with no explicit position filter, filter by category positions
            const catPositions = CATEGORY_POSITIONS[pickerTarget.category] || [];
            if (catPositions.length > 0) {
                filtered = filtered.filter(p => {
                    const pPositions = getPlayerPositions(p);
                    return pPositions.some(pPos => {
                        const comp = getCompatiblePositions(pPos);
                        return catPositions.some(cPos => comp.includes(cPos) || pPos === cPos);
                    });
                });
            }
        }

        // Intelligent Priority Sorting (Primary exact -> Secondary exact -> Compatible -> Overall rating)
        const reqPos = (pickerTarget?.type === 'xi' ? pickerTarget.position : pos) || pos || '';
        filtered.sort((a, b) => {
            if (reqPos) {
                const priA = getMatchPriority(a, reqPos);
                const priB = getMatchPriority(b, reqPos);
                if (priA !== priB) {
                    return priA - priB;
                }
            }
            return (b.overall || 0) - (a.overall || 0);
        });

        if (!pickerGrid) return;

        if (filtered.length === 0) {
            pickerGrid.innerHTML = `<div class="col-span-full text-center py-8 text-gray-400 text-sm">No available players found</div>`;
            return;
        }

        pickerGrid.innerHTML = filtered.map(p => `
            <div class="group cursor-pointer" onclick="window.MSim.selectPlayer(${p.id})">
                <div class="relative overflow-hidden rounded-xl bg-gray-50 dark:bg-navy-800 border border-gray-200/50 dark:border-navy-700/50 hover:border-gold-500/40 transition-all duration-200 hover:shadow-lg hover:-translate-y-0.5">
                    <div class="aspect-[3/4] player-card-img">
                        <img src="${p.frame_image_url}" alt="" class="frame-layer"
                             onerror="this.src=window.DEFAULT_FRAME_IMAGE_URL">
                        <img src="${p.player_image_url}" alt="${p.name}" class="player-layer"
                             onerror="this.src=window.DEFAULT_PLAYER_IMAGE_URL" loading="lazy">
                    </div>
                    <div class="p-2 sm:p-2.5">
                        <h4 class="font-bold text-navy-900 dark:text-white text-xs sm:text-sm truncate">${p.name}</h4>
                        <div class="flex items-center justify-between mt-1">
                            <span class="text-[10px] sm:text-xs text-gray-500 dark:text-gray-400 font-medium truncate max-w-[70%]">${p.primary_position}${p.secondary_position ? ' / ' + p.secondary_position : ''}</span>
                            <span class="text-[10px] sm:text-xs font-extrabold text-gold-500">${p.overall}</span>
                        </div>
                        <div class="text-[9px] sm:text-[10px] text-gray-400 dark:text-gray-500 mt-1 truncate">${flagImgHtml(p.nationality, 12)} ${p.nationality}</div>
                    </div>
                </div>
            </div>
        `).join('');
    }

    function showPickerModal() {
        if (!pickerModal) return;
        pickerModal.classList.remove('hidden');
        document.body.style.overflow = 'hidden';
        requestAnimationFrame(() => {
            pickerOverlay?.classList.add('opacity-100');
            pickerContent?.classList.add('opacity-100', 'scale-100');
            pickerContent?.classList.remove('opacity-0', 'scale-95');
        });
    }

    function closePickerModal() {
        if (!pickerModal) return;
        pickerOverlay?.classList.remove('opacity-100');
        pickerContent?.classList.remove('opacity-100', 'scale-100');
        pickerContent?.classList.add('opacity-0', 'scale-95');
        document.body.style.overflow = '';
        setTimeout(() => pickerModal.classList.add('hidden'), 250);
        pickerTarget = null;
    }

    // Picker event listeners
    pickerClose?.addEventListener('click', closePickerModal);
    pickerOverlay?.addEventListener('click', closePickerModal);
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape' && pickerModal && !pickerModal.classList.contains('hidden')) {
            closePickerModal();
        }
    });

    let pickerSearchTimeout = null;
    pickerSearch?.addEventListener('input', () => {
        clearTimeout(pickerSearchTimeout);
        pickerSearchTimeout = setTimeout(renderPickerGrid, 200);
    });
    pickerFilterNat?.addEventListener('change', renderPickerGrid);
    pickerFilterPos?.addEventListener('change', renderPickerGrid);


    // ============================================================
    // 7. PLAYER ASSIGNMENT
    // ============================================================
    function selectPlayer(playerId) {
        if (!pickerTarget) return;
        const player = allPlayers.find(p => p.id === playerId);
        if (!player) return;

        // Check not already selected
        if (getUsedPlayerIds().has(playerId)) return;

        if (pickerTarget.type === 'xi') {
            startingXI[pickerTarget.index] = player;
            renderPitch();
        } else if (pickerTarget.type === 'bench') {
            bench[pickerTarget.index] = player;
            renderBench();
        }

        updateSquadCounter();
        closePickerModal();
    }

    function removeXIPlayer(slotIndex) {
        delete startingXI[slotIndex];
        renderPitch();
        updateSquadCounter();
    }

    function removeBenchPlayer(benchIndex) {
        delete bench[benchIndex];
        renderBench();
        updateSquadCounter();
    }


    // ============================================================
    // 8. NAVIGATION BETWEEN STEPS
    // ============================================================
    btnStartBuilding?.addEventListener('click', () => {
        loadedSquadId = null;
        loadedSquadName = '';
        stepSetup.classList.add('hidden');
        stepSquad.classList.remove('hidden');
        if (formationLabel) formationLabel.textContent = selectedFormation;
        renderPitch();
        renderBench();
        updateSquadCounter();
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });

    btnBackSetup?.addEventListener('click', () => {
        stepSquad.classList.add('hidden');
        stepSetup.classList.remove('hidden');
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });

    // Saved Squads navigation
    btnOpenSavedSquads?.addEventListener('click', () => {
        stepSetup.classList.add('hidden');
        stepSavedSquads?.classList.remove('hidden');
        loadSavedSquadsGallery();
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });

    btnBackFromSaved?.addEventListener('click', () => {
        stepSavedSquads?.classList.add('hidden');
        stepSetup.classList.remove('hidden');
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });

    btnBuildNewFromGallery?.addEventListener('click', () => {
        loadedSquadId = null;
        loadedSquadName = '';
        startingXI = {};
        bench = {};
        stepSavedSquads?.classList.add('hidden');
        stepSquad.classList.remove('hidden');
        if (formationLabel) formationLabel.textContent = selectedFormation;
        renderPitch();
        renderBench();
        updateSquadCounter();
        window.scrollTo({ top: 0, behavior: 'smooth' });
    });


    // ============================================================
    // 9. SIMULATE MATCH (with Squad Reveal flow)
    // ============================================================
    btnSimulate?.addEventListener('click', async () => {
        hideValidationErrors();
        btnSimulate.disabled = true;
        btnSimulate.textContent = 'Validating...';

        // Build request payload
        const xiPayload = Object.entries(startingXI).map(([idx, p]) => ({
            player_id: p.id,
            slot_index: parseInt(idx),
        }));
        const benchPayload = Object.values(bench).map(p => ({
            player_id: p.id,
        }));

        try {
            // Step 1: Validate
            const valRes = await fetch('/api/match-simulator/validate-squad', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                body: JSON.stringify({
                    formation: selectedFormation,
                    starting_xi: xiPayload,
                    bench: benchPayload,
                }),
            });
            const valData = await valRes.json();

            if (!valData.valid) {
                showValidationErrors(valData.errors || ['Squad validation failed.']);
                btnSimulate.disabled = false;
                btnSimulate.textContent = 'Simulate Match ⚡';
                return;
            }

            // Step 2: Simulate (get full payload including AI squad)
            btnSimulate.textContent = 'Simulating...';
            const simRes = await fetch('/api/match-simulator/simulate', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                body: JSON.stringify({
                    difficulty: selectedDifficulty,
                    formation: selectedFormation,
                    starting_xi: xiPayload,
                    bench: benchPayload,
                }),
            });
            const simData = await simRes.json();

            if (simData.error) {
                showValidationErrors([simData.error]);
                btnSimulate.disabled = false;
                btnSimulate.textContent = 'Simulate Match ⚡';
                return;
            }

            // Step 3: Store simulation data and show Squad Reveal
            storedSimData = simData;
            stepSquad.classList.add('hidden');
            showSquadReveal(simData);

        } catch (err) {
            console.error('Simulation error:', err);
            showValidationErrors(['Network error. Please try again.']);
            btnSimulate.disabled = false;
            btnSimulate.textContent = 'Simulate Match ⚡';
        }
    });

    // Kick Off button — proceeds from Squad Reveal to animation
    btnKickOff?.addEventListener('click', async () => {
        if (!storedSimData) return;
        stepSquadReveal.classList.add('hidden');
        await playMatchAnimation(storedSimData);
        renderResult(storedSimData);
    });


    // ============================================================
    // 10. SQUAD REVEAL RENDERING
    // ============================================================
    function showSquadReveal(data) {
        stepSquadReveal.classList.remove('hidden');
        window.scrollTo({ top: 0, behavior: 'smooth' });

        // Render win probabilities if available
        const probContainer = document.getElementById('reveal-probabilities');
        if (probContainer && data.probabilities) {
            probContainer.classList.remove('hidden');
            probContainer.innerHTML = renderProbabilitiesBar(
                data.probabilities,
                data.user_team ? data.user_team.strength : null,
                data.ai_team ? data.ai_team.strength : null
            );
        }

        // Render user team pitch
        renderRevealPitch('reveal-user-pitch', data.user_team.starting_xi);
        renderRevealBench('reveal-user-bench', data.user_team.bench);

        // Render AI team pitch
        renderRevealPitch('reveal-ai-pitch', data.ai_team.starting_xi);
        renderRevealBench('reveal-ai-bench', data.ai_team.bench);
    }

    /**
     * Render a 3-way win / draw / loss probability bar.
     */
    function renderProbabilitiesBar(probs, userStrength, aiStrength) {
        if (!probs) return '';
        const userWin = probs.user_win || probs.win || 0;
        const draw = probs.draw || 0;
        const aiWin = probs.ai_win || probs.loss || 0;

        return `
        <div class="p-3.5 rounded-xl bg-gray-50 dark:bg-navy-800/60 border border-gray-200/50 dark:border-navy-700/50">
            <div class="flex items-center justify-between text-xs font-bold mb-2">
                <span class="text-gold-500">Your Team: ${userWin}%</span>
                <span class="text-gray-500 dark:text-gray-400">Draw: ${draw}%</span>
                <span class="text-navy-400 dark:text-navy-300">AI Select XI: ${aiWin}%</span>
            </div>
            <div class="flex h-3 rounded-full overflow-hidden bg-gray-200 dark:bg-navy-950 mb-2">
                <div class="bg-gold-500 transition-all duration-700" style="width: ${userWin}%" title="Your Win: ${userWin}%"></div>
                <div class="bg-gray-400 dark:bg-gray-500 transition-all duration-700" style="width: ${draw}%" title="Draw: ${draw}%"></div>
                <div class="bg-navy-600 dark:bg-navy-400 transition-all duration-700" style="width: ${aiWin}%" title="AI Win: ${aiWin}%"></div>
            </div>
            <div class="flex items-center justify-between text-[10px] text-gray-400 uppercase tracking-widest">
                <span>Rating: ${userStrength || '—'}</span>
                <span class="font-semibold text-navy-800 dark:text-gray-300">Simulated Match Probability</span>
                <span>Rating: ${aiStrength || '—'}</span>
            </div>
        </div>
        `;
    }

    /**
     * Render a read-only formation pitch for squad reveal.
     * Uses the selected formation's slot layout.
     */
    function renderRevealPitch(containerId, players) {
        const container = document.getElementById(containerId);
        if (!container) return;

        const slots = formations[selectedFormation];
        if (!slots || !players || players.length === 0) {
            container.innerHTML = '<p class="text-white/40 text-center text-xs py-4">No players</p>';
            return;
        }

        // Group slots by row
        const rows = {};
        slots.forEach((slot, idx) => {
            const row = slot.formation_row;
            if (!rows[row]) rows[row] = [];
            rows[row].push({ ...slot, slotIndex: idx });
        });

        const sortedRows = Object.keys(rows).sort((a, b) => a - b);

        container.innerHTML = sortedRows.map(rowKey => {
            const rowSlots = rows[rowKey].sort((a, b) => a.formation_order - b.formation_order);
            const gapClass = rowSlots.length <= 2 ? 'gap-3 sm:gap-6 lg:gap-8'
                : rowSlots.length <= 3 ? 'gap-2 sm:gap-4 lg:gap-6'
                : rowSlots.length === 4 ? 'gap-1.5 sm:gap-3 lg:gap-5'
                : 'gap-1 sm:gap-2 lg:gap-4';

            return `<div class="flex justify-center ${gapClass}">
                ${rowSlots.map(slot => {
                    const player = players[slot.slotIndex];
                    if (!player) return '';
                    return renderReadOnlyCard(player, { showFlag: true, size: 'sm' });
                }).join('')}
            </div>`;
        }).join('');
    }

    /**
     * Render a read-only bench for squad reveal.
     */
    function renderRevealBench(containerId, players) {
        const container = document.getElementById(containerId);
        if (!container) return;

        if (!players || players.length === 0) {
            container.innerHTML = '<p class="text-gray-400 text-xs">No bench players</p>';
            return;
        }

        container.innerHTML = players.map(p => renderReadOnlyBenchCard(p)).join('');
    }


    // ============================================================
    // 11. MATCH ANIMATION (Feature 1 — increased duration + goal events)
    // ============================================================
    async function playMatchAnimation(simData) {
        stepAnimation.classList.remove('hidden');
        if (animEvents) animEvents.innerHTML = '';

        // Separate goals into first half (min <= 45) and second half (min > 45)
        const allGoals = [
            ...(simData?.user_team?.goalscorers || []).map(g => ({ ...g, team: 'Your Team' })),
            ...(simData?.ai_team?.goalscorers || []).map(g => ({ ...g, team: 'AI' })),
        ].sort((a, b) => a.minute - b.minute);

        const firstHalfGoals = allGoals.filter(g => g.minute <= 45);
        const secondHalfGoals = allGoals.filter(g => g.minute > 45);

        const stages = [
            { text: '⚽ Kickoff',     delay: MATCH_TIMING.KICKOFF,     goals: [] },
            { text: 'First Half',     delay: MATCH_TIMING.FIRST_HALF,  goals: firstHalfGoals },
            { text: '🔄 Half-Time',   delay: MATCH_TIMING.HALF_TIME,   goals: [] },
            { text: 'Second Half',    delay: MATCH_TIMING.SECOND_HALF, goals: secondHalfGoals },
            { text: '🏁 Full-Time',   delay: MATCH_TIMING.FULL_TIME,   goals: [] },
        ];

        for (let i = 0; i < stages.length; i++) {
            const stage = stages[i];

            // Show stage label
            animStage.textContent = stage.text;
            animStage.classList.remove('opacity-0');
            animStage.classList.add('opacity-100');

            // If this stage has goals, stagger them during the stage's display window
            if (stage.goals.length > 0 && animEvents) {
                const goalDelay = Math.min(
                    MATCH_TIMING.EVENT_STAGGER,
                    Math.floor(stage.delay / (stage.goals.length + 1))
                );

                for (let g = 0; g < stage.goals.length; g++) {
                    await sleep(goalDelay);
                    const goal = stage.goals[g];
                    animEvents.innerHTML = `<div class="anim-event-item">⚽ ${goal.name} ${goal.minute}'</div>`;
                }
                // Remaining time after last goal
                const elapsed = stage.goals.length * goalDelay;
                const remaining = Math.max(100, stage.delay - elapsed);
                await sleep(remaining);
            } else {
                await sleep(stage.delay);
            }

            // Clear events and fade out stage (except last)
            if (animEvents) animEvents.innerHTML = '';
            if (i < stages.length - 1) {
                animStage.classList.remove('opacity-100');
                animStage.classList.add('opacity-0');
                await sleep(MATCH_TIMING.STAGE_GAP);
            }
        }

        await sleep(MATCH_TIMING.POST_FINAL);
        animStage.classList.remove('opacity-100');
        animStage.classList.add('opacity-0');
        stepAnimation.classList.add('hidden');
    }

    function sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }


    // ============================================================
    // 12. RESULT SCREEN RENDERING
    // ============================================================
    function renderResult(data) {
        stepResult.classList.remove('hidden');
        window.scrollTo({ top: 0, behavior: 'smooth' });

        // Badge
        const badge = document.getElementById('result-badge');
        if (badge) {
            if (data.result === 'win') {
                badge.textContent = '🏆 Victory';
                badge.className = 'inline-block px-4 py-1 rounded-full text-xs font-bold uppercase tracking-widest mb-4 bg-green-500/15 text-green-600 dark:text-green-400 border border-green-500/25';
            } else if (data.result === 'loss') {
                badge.textContent = '💔 Defeat';
                badge.className = 'inline-block px-4 py-1 rounded-full text-xs font-bold uppercase tracking-widest mb-4 bg-accent-500/15 text-accent-600 dark:text-accent-400 border border-accent-500/25';
            } else {
                badge.textContent = '🤝 Draw';
                badge.className = 'inline-block px-4 py-1 rounded-full text-xs font-bold uppercase tracking-widest mb-4 bg-gray-500/15 text-gray-600 dark:text-gray-400 border border-gray-500/25';
            }
        }

        // Scores
        const userScoreEl = document.getElementById('result-user-score');
        const aiScoreEl = document.getElementById('result-ai-score');
        if (userScoreEl) userScoreEl.textContent = data.user_team.score;
        if (aiScoreEl) aiScoreEl.textContent = data.ai_team.score;

        // Stats & Probability bars
        renderStatsBars(
            data.user_team.stats,
            data.ai_team.stats,
            data.probabilities,
            data.user_team ? data.user_team.strength : null,
            data.ai_team ? data.ai_team.strength : null
        );

        // Goalscorers
        renderGoalscorers('result-user-goals', data.user_team.goalscorers);
        renderGoalscorers('result-ai-goals', data.ai_team.goalscorers);

        // Substitutions
        renderSubstitutions('result-user-subs', data.user_team.substitutions);
        renderSubstitutions('result-ai-subs', data.ai_team.substitutions);

        // MOTM
        renderMOTM(data.motm, data);

        // Player Ratings
        renderPlayerRatings(data);

        // Analysis
        const analysisEl = document.getElementById('result-analysis');
        if (analysisEl) analysisEl.textContent = data.match_analysis;
    }

    function renderStatsBars(userStats, aiStats, probs, userStrength, aiStrength) {
        const container = document.getElementById('result-stats');
        if (!container) return;

        let probHtml = '';
        if (probs) {
            probHtml = `
            <div class="mb-4">
                <p class="text-center text-[10px] text-gray-400 uppercase tracking-widest mb-1.5 font-semibold">Simulated Outcome Probabilities</p>
                ${renderProbabilitiesBar(probs, userStrength, aiStrength)}
            </div>
            `;
        }

        const stats = [
            { label: 'Possession', user: userStats.possession, ai: aiStats.possession, suffix: '%' },
            { label: 'Shots', user: userStats.shots, ai: aiStats.shots, suffix: '' },
            { label: 'Shots on Target', user: userStats.shots_on_target, ai: aiStats.shots_on_target, suffix: '' },
        ];

        container.innerHTML = probHtml + stats.map(s => {
            const total = s.user + s.ai || 1;
            const userPct = (s.user / total) * 100;
            const aiPct = (s.ai / total) * 100;
            return `
            <div class="flex items-center gap-3">
                <span class="w-12 text-right text-sm font-bold text-navy-900 dark:text-white">${s.user}${s.suffix}</span>
                <div class="flex-1 flex h-2.5 rounded-full overflow-hidden bg-gray-100 dark:bg-navy-800">
                    <div class="bg-gold-500 rounded-l-full transition-all duration-700" style="width: ${userPct}%"></div>
                    <div class="bg-navy-300 dark:bg-navy-600 rounded-r-full transition-all duration-700" style="width: ${aiPct}%"></div>
                </div>
                <span class="w-12 text-left text-sm font-bold text-navy-900 dark:text-white">${s.ai}${s.suffix}</span>
            </div>
            <p class="text-center text-[10px] text-gray-400 uppercase tracking-widest -mt-1 mb-1">${s.label}</p>
            `;
        }).join('');
    }

    function renderGoalscorers(containerId, scorers) {
        const el = document.getElementById(containerId);
        if (!el) return;
        if (!scorers || scorers.length === 0) {
            el.innerHTML = '<p class="text-gray-400 text-xs italic">No goals</p>';
            return;
        }
        el.innerHTML = scorers.map(s =>
            `<div class="flex items-center gap-2">
                <span class="text-gold-500 text-xs">⚽</span>
                <span class="font-medium">${s.name}</span>
                <span class="text-gray-400 text-xs ml-auto">${s.minute}'</span>
            </div>`
        ).join('');
    }

    function renderSubstitutions(containerId, subs) {
        const el = document.getElementById(containerId);
        if (!el) return;
        if (!subs || subs.length === 0) {
            el.innerHTML = '<p class="text-gray-400 text-xs italic">No substitutions</p>';
            return;
        }
        el.innerHTML = subs.map(s =>
            `<div class="flex items-center gap-2 text-xs sm:text-sm">
                <span class="text-green-500">▲</span>
                <span class="font-medium">${s.player_on}</span>
                <span class="text-accent-500">▼</span>
                <span class="text-gray-400">${s.player_off}</span>
                <span class="text-gray-400 ml-auto">${s.minute}'</span>
            </div>`
        ).join('');
    }


    // ============================================================
    // 13. MOTM RENDERING (Enhanced — Feature 4)
    // ============================================================
    function renderMOTM(motm, data) {
        if (!motm) return;

        const motmName = document.getElementById('motm-name');
        const motmDetails = document.getElementById('motm-details');
        const motmOverall = document.getElementById('motm-overall');
        const motmMatchRating = document.getElementById('motm-match-rating');
        const motmGoals = document.getElementById('motm-goals');
        const motmFrame = document.getElementById('motm-frame');
        const motmPlayer = document.getElementById('motm-player');

        // Find the full player data for images
        const teamData = motm.team === 'user' ? data.user_team : data.ai_team;
        const playerData = teamData.starting_xi.find(p => p.name === motm.name);

        if (motmFrame && playerData) motmFrame.src = playerData.frame_image_url || window.DEFAULT_FRAME_IMAGE_URL;
        if (motmPlayer && playerData) {
            motmPlayer.src = playerData.player_image_url || window.DEFAULT_PLAYER_IMAGE_URL;
            motmPlayer.alt = motm.name;
        }

        if (motmName) motmName.textContent = motm.name;
        if (motmDetails) {
            const teamLabel = motm.team === 'user' ? 'Your Team' : 'AI Select XI';
            motmDetails.innerHTML = `${flagImgHtml(motm.nationality, 14)} ${motm.nationality} · ${motm.primary_position} · ${teamLabel}`;
        }

        // Overall rating badge
        if (motmOverall) {
            motmOverall.innerHTML = `⭐${motm.overall}`;
        }

        // Match rating (color-coded)
        if (motmMatchRating) {
            const colorClass = RATING_COLORS[motm.rating_color] || 'rating-gold';
            motmMatchRating.className = `match-rating-badge ${colorClass}`;
            motmMatchRating.textContent = motm.rating.toFixed(1);
        }

        // Goals (only show if > 0)
        if (motmGoals) {
            if (motm.goals && motm.goals > 0) {
                motmGoals.textContent = `⚽ ${motm.goals} Goal${motm.goals > 1 ? 's' : ''}`;
                motmGoals.classList.remove('hidden');
            } else {
                motmGoals.classList.add('hidden');
            }
        }
    }


    // ============================================================
    // 14. PLAYER RATINGS RENDERING (Feature 3 + 5)
    // ============================================================
    function renderPlayerRatings(data) {
        renderTeamRatings('result-user-ratings', data.user_team, data);
        renderTeamRatings('result-ai-ratings', data.ai_team, data);
    }

    function renderTeamRatings(containerId, teamData, fullData) {
        const container = document.getElementById(containerId);
        if (!container) return;

        const ratings = teamData.ratings;
        if (!ratings) {
            container.innerHTML = '<p class="text-gray-400 text-xs">No ratings available</p>';
            return;
        }

        let html = '';

        // Starting XI ratings
        if (ratings.starting_xi && ratings.starting_xi.length > 0) {
            html += '<p class="text-[10px] font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-widest mb-1.5">Starting XI</p>';
            html += ratings.starting_xi.map(r => renderRatingRow(r, teamData.starting_xi)).join('');
        }

        // Bench ratings
        if (ratings.bench && ratings.bench.length > 0) {
            html += '<p class="text-[10px] font-semibold text-gray-400 dark:text-gray-500 uppercase tracking-widest mb-1.5 mt-3">Bench</p>';
            html += ratings.bench.map(r => renderRatingRow(r, teamData.bench)).join('');
        }

        container.innerHTML = html;
    }

    /**
     * Render a single player rating row.
     * Shows flag, name, position, overall, and color-coded match rating badge.
     */
    function renderRatingRow(ratingEntry, playerList) {
        // Find matching player data for additional fields
        const player = (playerList || []).find(p => p.name === ratingEntry.name);
        const nationality = player?.nationality || '';
        const position = player?.primary_position || '';
        const overall = player?.overall || '';

        return `
        <div class="flex items-center gap-2 py-1 border-b border-gray-100 dark:border-navy-800/50 last:border-0">
            <span class="flex-shrink-0">${flagImgHtml(nationality, 12)}</span>
            <span class="font-medium text-xs text-navy-900 dark:text-white truncate flex-1">${ratingEntry.name}</span>
            <span class="text-[9px] text-gray-400 dark:text-gray-500 flex-shrink-0">${position}</span>
            <span class="text-[9px] font-bold text-gold-500 flex-shrink-0 w-6 text-right">${overall}</span>
            ${getRatingBadgeHtml(ratingEntry.rating, ratingEntry.rating_color)}
        </div>`;
    }


    // ============================================================
    // 15. VALIDATION ERROR DISPLAY
    // ============================================================
    function showValidationErrors(errors) {
        if (!validationErrors || !validationErrorList) return;
        validationErrorList.innerHTML = errors.map(e => `<li>• ${e}</li>`).join('');
        validationErrors.classList.remove('hidden');
    }

    function hideValidationErrors() {
        if (validationErrors) validationErrors.classList.add('hidden');
    }


    // ============================================================
    // 16. PLAY AGAIN
    // ============================================================
    btnPlayAgain?.addEventListener('click', () => {
        // Reset state
        startingXI = {};
        bench = {};
        selectedDifficulty = 'normal';
        selectedFormation = '4-3-3';
        storedSimData = null;
        loadedSquadId = null;
        loadedSquadName = '';

        // Reset UI
        stepResult.classList.add('hidden');
        stepSquadReveal.classList.add('hidden');
        stepSetup.classList.remove('hidden');
        btnSimulate.disabled = true;
        btnSimulate.textContent = 'Simulate Match ⚡';
        if (btnSaveSquad) btnSaveSquad.disabled = true;
        hideValidationErrors();
        renderFormationButtons();

        // Reset difficulty selection
        difficultyCards.forEach(c => {
            c.classList.remove('ring-2', 'ring-gold-500/30', 'border-gold-500/40', 'dark:border-gold-500/30', 'bg-gold-50/50', 'dark:bg-gold-500/5');
            c.classList.add('border-gray-200/50', 'dark:border-navy-800/50', 'bg-white', 'dark:bg-navy-900');
        });
        // Highlight normal
        const normalCard = document.querySelector('[data-difficulty="normal"]');
        if (normalCard) {
            normalCard.classList.remove('border-gray-200/50', 'dark:border-navy-800/50', 'bg-white', 'dark:bg-navy-900');
            normalCard.classList.add('ring-2', 'ring-gold-500/30', 'border-gold-500/40', 'dark:border-gold-500/30', 'bg-gold-50/50', 'dark:bg-gold-500/5');
        }

        window.scrollTo({ top: 0, behavior: 'smooth' });
    });


    // ============================================================
    // 17. SAVED SQUADS — GALLERY
    // ============================================================

    async function loadSavedSquadsGallery() {
        if (!savedSquadsGrid) return;
        savedSquadsGrid.innerHTML = '<div class="col-span-full text-center py-8 text-gray-400 text-sm">Loading saved squads...</div>';

        try {
            const res = await fetch('/api/saved-squads');

            // If not logged in, show sign-in prompt instead of error
            if (res.status === 401) {
                if (savedSquadsCount) savedSquadsCount.textContent = '';
                savedSquadsGrid.innerHTML = `
                    <div class="col-span-full saved-squads-empty">
                        <div class="text-3xl mb-3">🔒</div>
                        <h3 class="font-bold text-navy-900 dark:text-white text-lg mb-2">Sign In to Save Squads</h3>
                        <p class="text-gray-400 dark:text-gray-500 text-sm mb-4">Create an account or sign in to save and manage your squads.</p>
                        <a href="/signin"
                            class="inline-block px-6 py-2.5 rounded-xl bg-gold-500 hover:bg-gold-600 text-navy-950 font-bold text-sm uppercase tracking-wider transition-all">
                            Sign In
                        </a>
                        <a href="/signup"
                            class="inline-block ml-2 px-6 py-2.5 rounded-xl bg-navy-800 hover:bg-navy-700 text-white font-bold text-sm uppercase tracking-wider transition-all">
                            Create Account
                        </a>
                    </div>`;
                return;
            }

            const data = await res.json();
            const squads = data.squads || [];

            if (savedSquadsCount) {
                savedSquadsCount.textContent = squads.length > 0 ? `(${squads.length})` : '';
            }

            if (squads.length === 0) {
                savedSquadsGrid.innerHTML = `
                    <div class="col-span-full saved-squads-empty">
                        <div class="text-3xl mb-3">📋</div>
                        <h3 class="font-bold text-navy-900 dark:text-white text-lg mb-2">No Saved Squads Yet</h3>
                        <p class="text-gray-400 dark:text-gray-500 text-sm mb-4">Build your first squad and save it for quick reuse.</p>
                        <button onclick="document.getElementById('btn-build-new-from-gallery').click()"
                            class="px-6 py-2.5 rounded-xl bg-gold-500 hover:bg-gold-600 text-navy-950 font-bold text-sm uppercase tracking-wider transition-all cursor-pointer">
                            Build Your First Squad
                        </button>
                    </div>`;
                return;
            }

            savedSquadsGrid.innerHTML = squads.map(sq => {
                const createdDate = sq.created_at ? new Date(sq.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }) : '';
                const updatedDate = sq.updated_at ? new Date(sq.updated_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' }) : '';

                return `
                <div class="saved-squad-card p-4 sm:p-5">
                    <div class="flex items-start justify-between mb-3">
                        <div class="flex-1 min-w-0">
                            <h3 class="font-bold text-navy-900 dark:text-white text-sm sm:text-base truncate">${escapeHtml(sq.name)}</h3>
                            <div class="flex items-center gap-2 mt-1">
                                <span class="inline-block px-2 py-0.5 rounded-full text-[10px] font-bold bg-gold-500/15 text-gold-600 dark:text-gold-400 border border-gold-500/25">${sq.formation}</span>
                                <span class="text-[10px] text-gray-400 dark:text-gray-500">${sq.total_count} players</span>
                            </div>
                        </div>
                    </div>
                    <div class="flex items-center gap-3 text-[10px] text-gray-400 dark:text-gray-500 mb-3">
                        <span>XI: ${sq.starter_count}/11</span>
                        <span>Bench: ${sq.bench_count}/7</span>
                        ${updatedDate ? `<span class="ml-auto">${updatedDate}</span>` : ''}
                    </div>
                    <div class="card-actions">
                        <button class="card-action-btn btn-use" onclick="window.MSim.useSquad('${sq.id}')">Use Squad</button>
                        <button class="card-action-btn btn-edit" onclick="window.MSim.editSquad('${sq.id}')">Edit</button>
                        <button class="card-action-btn btn-duplicate" onclick="window.MSim.duplicateSquad('${sq.id}')">Duplicate</button>
                        <button class="card-action-btn btn-delete" onclick="window.MSim.confirmDeleteSquad('${sq.id}', '${escapeHtml(sq.name).replace(/'/g, "\\'")}')">
                            <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"/></svg>
                        </button>
                    </div>
                </div>`;
            }).join('');

        } catch (err) {
            console.error('Failed to load saved squads:', err);
            savedSquadsGrid.innerHTML = '<div class="col-span-full text-center py-8 text-accent-500 text-sm">Failed to load saved squads. Please try again.</div>';
        }
    }

    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }


    // ============================================================
    // 18. SAVED SQUADS — USE / EDIT / LOAD
    // ============================================================

    /**
     * Load a saved squad into the Squad Builder.
     * mode: 'use' = fresh use (loadedSquadId = null), 'edit' = edit mode (loadedSquadId = id)
     */
    async function loadSquadIntoBuilder(squadId, mode) {
        try {
            const res = await fetch(`/api/saved-squads/${squadId}`);
            if (!res.ok) {
                const errData = await res.json();
                alert(errData.error || 'Failed to load squad.');
                return;
            }
            const data = await res.json();

            // Set formation
            if (data.formation && formations[data.formation]) {
                selectedFormation = data.formation;
                renderFormationButtons();
            }

            // Clear current selections
            startingXI = {};
            bench = {};

            // Track unavailable players
            let hasUnavailable = false;

            // Populate starters
            for (const p of data.starters) {
                const slotIdx = parseInt(p.slot);
                if (p.available) {
                    // Find player in allPlayers for consistent object reference
                    const localPlayer = allPlayers.find(lp => lp.id === p.id);
                    if (localPlayer) {
                        startingXI[slotIdx] = localPlayer;
                    } else {
                        startingXI[slotIdx] = p;
                    }
                } else {
                    hasUnavailable = true;
                    // Leave slot empty — user must replace
                }
            }

            // Populate bench
            // Map bench category to bench indices: GK=0, DEF=1,2, MID=3,4, ATT=5,6
            const benchCategoryIndices = { 'GK': [0], 'DEF': [1, 2], 'MID': [3, 4], 'ATT': [5, 6] };
            const usedBenchIndices = new Set();

            for (const p of data.bench) {
                if (p.available) {
                    const cat = p.slot; // bench category
                    const possibleIndices = benchCategoryIndices[cat] || [];
                    const freeIdx = possibleIndices.find(i => !usedBenchIndices.has(i));
                    if (freeIdx !== undefined) {
                        const localPlayer = allPlayers.find(lp => lp.id === p.id);
                        bench[freeIdx] = localPlayer || p;
                        usedBenchIndices.add(freeIdx);
                    }
                } else {
                    hasUnavailable = true;
                }
            }

            // Set loaded squad tracking
            if (mode === 'edit') {
                loadedSquadId = squadId;
                loadedSquadName = data.name;
            } else {
                loadedSquadId = null;
                loadedSquadName = '';
            }

            // Navigate to squad builder
            stepSavedSquads?.classList.add('hidden');
            stepSetup.classList.add('hidden');
            stepSquad.classList.remove('hidden');
            if (formationLabel) formationLabel.textContent = selectedFormation;
            renderPitch();
            renderBench();
            updateSquadCounter();
            window.scrollTo({ top: 0, behavior: 'smooth' });

            if (hasUnavailable) {
                showValidationErrors(['Some players are no longer available. Please replace them before continuing.']);
            }

        } catch (err) {
            console.error('Failed to load squad:', err);
            alert('Network error loading squad. Please try again.');
        }
    }


    // ============================================================
    // 19. SAVED SQUADS — SAVE / UPDATE
    // ============================================================

    btnSaveSquad?.addEventListener('click', () => {
        if (loadedSquadId) {
            // Editing an existing squad — offer update or save-as-new
            saveMode = 'update';
            if (saveSquadTitle) saveSquadTitle.textContent = 'Update Squad';
            if (saveSquadSubtitle) saveSquadSubtitle.textContent = `Update "${loadedSquadName}" or save as a new squad.`;
            if (saveSquadNameInput) saveSquadNameInput.value = loadedSquadName;
            if (saveSquadConfirm) saveSquadConfirm.textContent = 'Update';
        } else {
            // New squad
            saveMode = 'new';
            if (saveSquadTitle) saveSquadTitle.textContent = 'Save Squad';
            if (saveSquadSubtitle) saveSquadSubtitle.textContent = 'Give your squad a name to save it for later.';
            if (saveSquadNameInput) saveSquadNameInput.value = '';
            if (saveSquadConfirm) saveSquadConfirm.textContent = 'Save';
        }
        if (saveSquadError) { saveSquadError.classList.add('hidden'); saveSquadError.textContent = ''; }
        showSaveModal();
    });

    saveSquadCancel?.addEventListener('click', closeSaveModal);
    saveSquadOverlay?.addEventListener('click', closeSaveModal);

    saveSquadConfirm?.addEventListener('click', async () => {
        const name = (saveSquadNameInput?.value || '').trim();
        if (!name) {
            if (saveSquadError) {
                saveSquadError.textContent = 'Please enter a squad name.';
                saveSquadError.classList.remove('hidden');
            }
            return;
        }

        // Build payloads
        const xiPayload = Object.entries(startingXI).map(([idx, p]) => ({
            player_id: p.id,
            slot_index: parseInt(idx),
        }));
        const benchPayload = Object.values(bench).map(p => ({
            player_id: p.id,
        }));

        const body = {
            name: name,
            formation: selectedFormation,
            starting_xi: xiPayload,
            bench: benchPayload,
        };

        try {
            let res;
            if (saveMode === 'update' && loadedSquadId) {
                res = await fetch(`/api/saved-squads/${loadedSquadId}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                    body: JSON.stringify(body),
                });
            } else {
                res = await fetch('/api/saved-squads', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                    body: JSON.stringify(body),
                });
            }

            const result = await res.json();

            if (!res.ok) {
                const errorMsg = result.errors ? result.errors.join(' ') : (result.error || 'Save failed.');
                // Handle login-required response
                if (result.login_required) {
                    closeSaveModal();
                    showTemporaryToast('Please sign in to save squads.');
                    setTimeout(() => { window.location.href = '/signin'; }, 1500);
                    return;
                }
                if (saveSquadError) {
                    saveSquadError.textContent = errorMsg;
                    saveSquadError.classList.remove('hidden');
                }
                return;
            }

            // Success — update tracking
            if (saveMode === 'new' && result.id) {
                loadedSquadId = result.id;
            }
            loadedSquadName = name;

            closeSaveModal();

            // Show brief success feedback
            showTemporaryToast(saveMode === 'update' ? 'Squad updated!' : 'Squad saved!');

        } catch (err) {
            console.error('Save squad error:', err);
            if (saveSquadError) {
                saveSquadError.textContent = 'Network error. Please try again.';
                saveSquadError.classList.remove('hidden');
            }
        }
    });

    // Enter key in name input triggers save
    saveSquadNameInput?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            saveSquadConfirm?.click();
        }
    });

    function showSaveModal() {
        if (!saveSquadModal) return;
        saveSquadModal.classList.remove('hidden');
        document.body.style.overflow = 'hidden';
        requestAnimationFrame(() => {
            saveSquadOverlay?.classList.add('opacity-100');
            saveSquadContent?.classList.add('opacity-100', 'scale-100');
            saveSquadContent?.classList.remove('opacity-0', 'scale-95');
            saveSquadNameInput?.focus();
        });
    }

    function closeSaveModal() {
        if (!saveSquadModal) return;
        saveSquadOverlay?.classList.remove('opacity-100');
        saveSquadContent?.classList.remove('opacity-100', 'scale-100');
        saveSquadContent?.classList.add('opacity-0', 'scale-95');
        document.body.style.overflow = '';
        setTimeout(() => saveSquadModal.classList.add('hidden'), 250);
    }


    // ============================================================
    // 20. SAVED SQUADS — DELETE CONFIRMATION
    // ============================================================

    function confirmDeleteSquad(squadId, squadName) {
        pendingDeleteId = squadId;
        pendingDeleteName = squadName;
        if (deleteSquadName) deleteSquadName.textContent = squadName;
        showDeleteModal();
    }

    deleteSquadCancel?.addEventListener('click', closeDeleteModal);
    deleteSquadOverlay?.addEventListener('click', closeDeleteModal);

    deleteSquadConfirm?.addEventListener('click', async () => {
        if (!pendingDeleteId) return;
        try {
            const res = await fetch(`/api/saved-squads/${pendingDeleteId}`, {
                method: 'DELETE',
                headers: { 'X-CSRFToken': csrfToken },
            });
            if (res.ok) {
                closeDeleteModal();
                loadSavedSquadsGallery();
                showTemporaryToast('Squad deleted.');
            } else {
                const errData = await res.json();
                alert(errData.error || 'Failed to delete squad.');
            }
        } catch (err) {
            console.error('Delete squad error:', err);
            alert('Network error. Please try again.');
        }
    });

    function showDeleteModal() {
        if (!deleteSquadModal) return;
        deleteSquadModal.classList.remove('hidden');
        document.body.style.overflow = 'hidden';
        requestAnimationFrame(() => {
            deleteSquadOverlay?.classList.add('opacity-100');
            deleteSquadContent?.classList.add('opacity-100', 'scale-100');
            deleteSquadContent?.classList.remove('opacity-0', 'scale-95');
        });
    }

    function closeDeleteModal() {
        if (!deleteSquadModal) return;
        deleteSquadOverlay?.classList.remove('opacity-100');
        deleteSquadContent?.classList.remove('opacity-100', 'scale-100');
        deleteSquadContent?.classList.add('opacity-0', 'scale-95');
        document.body.style.overflow = '';
        setTimeout(() => {
            deleteSquadModal.classList.add('hidden');
            pendingDeleteId = null;
            pendingDeleteName = '';
        }, 250);
    }


    // ============================================================
    // 21. SAVED SQUADS — DUPLICATE
    // ============================================================

    async function duplicateSquad(squadId) {
        try {
            const res = await fetch(`/api/saved-squads/${squadId}/duplicate`, {
                method: 'POST',
                headers: { 'X-CSRFToken': csrfToken },
            });
            if (res.ok) {
                loadSavedSquadsGallery();
                showTemporaryToast('Squad duplicated!');
            } else {
                const errData = await res.json();
                alert(errData.error || 'Failed to duplicate squad.');
            }
        } catch (err) {
            console.error('Duplicate squad error:', err);
            alert('Network error. Please try again.');
        }
    }


    // ============================================================
    // 22. TOAST NOTIFICATION
    // ============================================================

    function showTemporaryToast(message) {
        const toast = document.createElement('div');
        toast.className = 'fixed bottom-6 left-1/2 -translate-x-1/2 z-[200] px-5 py-2.5 rounded-xl bg-navy-800 dark:bg-navy-700 text-white text-sm font-semibold shadow-xl transition-all duration-300 opacity-0 translate-y-4';
        toast.textContent = message;
        document.body.appendChild(toast);

        requestAnimationFrame(() => {
            toast.classList.remove('opacity-0', 'translate-y-4');
            toast.classList.add('opacity-100', 'translate-y-0');
        });

        setTimeout(() => {
            toast.classList.remove('opacity-100', 'translate-y-0');
            toast.classList.add('opacity-0', 'translate-y-4');
            setTimeout(() => toast.remove(), 300);
        }, 2000);
    }


    // ============================================================
    // GLOBAL API (for onclick handlers in template)
    // ============================================================
    window.MSim = {
        onSlotClick: (slotIndex, position) => {
            openPicker('xi', slotIndex, position, getCategory(position));
        },
        openBenchPicker: (benchIndex, category) => {
            openPicker('bench', benchIndex, '', category);
        },
        selectPlayer,
        removeXIPlayer,
        removeBenchPlayer,
        useSquad: (id) => loadSquadIntoBuilder(id, 'use'),
        editSquad: (id) => loadSquadIntoBuilder(id, 'edit'),
        confirmDeleteSquad,
        duplicateSquad,
    };

    // Auto-load saved squad if 'load' parameter is present in URL
    const urlParams = new URLSearchParams(window.location.search);
    const loadParam = urlParams.get('load');
    if (loadParam) {
        loadSquadIntoBuilder(loadParam, 'use');
    }

});
