// uetl — the one STATE object.
// A classic script: it shares the global scope with the others, in the order of index.html.

// The names the screen gives the four model sizes (D28): one table, read by the suggestions of the Translator
// tab and by the retranslate wizard. The key is the tier id of model_tiers; the text goes through t().
const TIER_NAMES = { extra_light: 'Extra light', light: 'Light', medium: 'Medium', full: 'Heavy' };

const STATE = {
  current: null,
  games: [],
  languages: {},
  sourceLanguages: {},
  // More target languages (Google and the AI on your PC only), offered while experimentalOn (Tools).
  experimentalLanguages: {},
  experimentalOn: false,
  nativeNames: {},
  offlinePairs: [],
  picker: null,
  // T1.3: the typing pieces shown in the Tools dialog ({ slug, ids }); only these are removed.
  prune: null,
  // C22: the UE4SS of the current game (check_install), drawn in the Tools card.
  ue4ss: null,
  bridgeMode: '',
  detectedPath: '',
  add: null,
  addStep: 'pick',
  addBusy: false,
  addRisk: false,
  // The pair chosen in Add game, and the target a game already in uetl had (kept on the list).
  addSource: '',
  addTarget: '',
  addSavedTarget: '',
  // { from, to }: the offline translator moved the pair of Add game (pickTranslator in mode.js).
  addOfflineMove: null,
  addSlug: '',
  procRows: [],
  entries: { offset: 0, limit: 200, filter: 'all', query: '' },
  tab: 'home',
  home: null,
  gameOpen: false,
  settingsLoaded: false,
  // Which game the style box belongs to (the backend saves the style per game).
  styleGame: '',
  settingsTimer: null,
  settingsError: '',  // why the last save of the settings failed ('' when it did not)
  // Every text of the game (translated, waiting and failed): what "Retranslate everything" takes.
  entryTotal: 0,
  // Translated images of the game, for the "Delete translated images" question.
  imageTextures: 0,
  dropTimer: null,
  opusDownloadTimer: null,
  ollama: { running: false, version: '', installed: true, error: '', busy: false },
  imageModels: [],
  imageModelsKey: null,
  imageModelsLoading: false,
  imageTextModel: '',
  // Last answer of opus_model_status: re-rendered when the window language changes.
  opusStatus: null,
  // A "stop translation" request is being sent: do not re-enable the button yet.
  stopping: false,
  // W25: fields that used to appear only when first written.
  // The retranslate wizard while it is open (texts-wizard.js).
  rt: null,
  // The "AI on your PC" setup while it is open (ai-setup.js): { step, model, pulling, test, warned,
  // from, ... }; null when closed.
  aiSetup: null,
  fixes: null,  // easy mode 6: { combos, fontfix } of the current game (setFixes in tools.js)
  help: null,   // easy mode 6: the open "Something wrong?" answer ({ topic }) or null
  // Easy mode 7 (mode.js): 'simple' or 'advanced' (null until get_settings answers: Simple), and
  // whether the config had the key (false only for a config from before the modes: said once).
  uiMode: null,
  uiModeSaved: true,
  translatorPick: null,  // the Simple choice of translator while it is open ({ busy })
  // Fase 8: the last answer of each log box ({ entries, lines }), redrawn when the language changes
  statusLog: null,
  installLog: null,
  imagesLog: null,
  // The stats of the last progress answer (counts of the Texts filters).
  entryStats: null,
  // The model choices of the Translator tab: tiers, fit on this card and what Ollama has.
  suggestedTiers: [],
  tierFit: null,
  installedModels: null,
  // W20: the install started from the overview ({slug, running, log}), null when none.
  homeInstall: null,
  // W20: the model being downloaded outside the wizard ({model, ...pull state}), null when none.
  modelPull: null,
  // W15: the last scan result announced, per game (images.js).
  imagesScanShown: {},
  // W11: the result of an Add game install that ended while another tab was open.
  addResultUnseen: false,
  // W16: the last answers drawn in JavaScript, drawn again when the window language changes.
  checks: null,
  installedCount: null,
  modelFit: null,
  addResult: null,
  // W22: the limits of the number boxes of the Translator tab (get_settings, the C14 table).
  settingRanges: {},
};
