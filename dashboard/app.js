const statusLabels = {
  review: '검토 필요', blocked: '실행 차단', applied: '자동 처리',
  pending: '검사 중', stale: '재검사 필요', historical: '이전 검사',
  unchecked: '검사 기록 없음', unavailable: '판정 확인 불가', error: '실행 오류',
};
const statusPaths = {
  applied: 'm3.5 8 3 3 6-6',
  review: 'M8 4.2v4.5m0 2.7h.01',
  blocked: 'm4.7 4.7 6.6 6.6m0-6.6-6.6 6.6',
  historical: 'M4.4 4v3H7.4M4.4 7a4.3 4.3 0 1 1 .2 3.6M8.6 5.7v2.4l1.8 1',
  unchecked: 'M4.6 8h6.8',
  pending: 'M8 3.3a4.7 4.7 0 1 1 0 9.4 4.7 4.7 0 0 1 0-9.4Zm0 2.1v2.8l1.8 1',
  stale: 'M11.8 4.2v3H8.7m3.1 0a4.3 4.3 0 1 0-.4 3.8',
  unavailable: 'M6 6.3a2 2 0 1 1 3.3 1.5C8.3 8.6 8 8.8 8 9.8m0 2h.01',
  error: 'M8 3 13 12H3L8 3Zm0 3.3v2.2m0 1.6h.01',
};
const svgNamespace = 'http://www.w3.org/2000/svg';
const kindLabels = { Issue: '제보', PR: '수정 요청' };
const inbox = document.querySelector('#inbox');
const search = document.querySelector('#search');
const kindButtons = document.querySelectorAll('[data-kind]');
const statusFilter = document.querySelector('#status-filter');
const switchView = document.querySelector('#switch-view');
const listTools = document.querySelector('#list-tools');
const explorer = document.querySelector('#explorer');
const resetFilters = document.querySelector('#reset-filters');
const map = document.querySelector('#map');
const mapRoot = document.querySelector('#map-root');
const mapCount = document.querySelector('#map-count');
const mapNodes = document.querySelector('#map-nodes');
const mapLines = document.querySelector('#map-lines');
const mapFooter = document.querySelector('#map-footer');
const statusLegend = document.querySelector('#status-legend');
const mapPager = document.querySelector('#map-pager');
const mapPrev = document.querySelector('#map-prev');
const mapNext = document.querySelector('#map-next');
const mapPageLabel = document.querySelector('#map-page');
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
const narrowMap = matchMedia('(max-width: 680px)');
const emptyList = document.querySelector('#empty-list');
const detailPanel = document.querySelector('#detail-panel');
const closeDetail = document.querySelector('#close-detail');
const toggleDetail = document.querySelector('#toggle-detail');
const detailContent = document.querySelector('#detail-content');
const reviewBody = document.querySelector('#review-body');
const itemTitle = document.querySelector('#item-title');
const itemStatus = document.querySelector('#item-status');
const itemSummary = document.querySelector('#item-summary');
const itemReason = document.querySelector('#item-reason');
const locationRow = document.querySelector('#location-row');
const labelsRow = document.querySelector('#labels-row');
const resultRow = document.querySelector('#result-row');
const policyRow = document.querySelector('#policy-row');
const runtimeRow = document.querySelector('#runtime-row');
const itemSource = document.querySelector('#item-source');
const runSource = document.querySelector('#run-source');
const connection = document.querySelector('#connection');
const repositoryLink = document.querySelector('#repository-link');
const refresh = document.querySelector('#refresh');
const historyPanel = document.querySelector('#history');
const historyStatus = document.querySelector('#history-status');
const historyList = document.querySelector('#history-list');
const prContext = document.querySelector('#pr-context');
const scoreStatus = document.querySelector('#contributor-score-status');
const scoreContent = document.querySelector('#contributor-score-content');
const scoreBreakdown = document.querySelector('#contributor-score-breakdown');
const scoreFactorLabels = {
  accountAge: 'GitHub 가입일', publicIssues: '공개 Issue',
  publicMerged: '다른 저장소 공개 병합 PR', repositoryMerged: '이 저장소 병합 PR',
};
const contributionPanel = document.querySelector('#contributions');
const contributionSummary = document.querySelector('#contribution-summary');
const contributionTotal = document.querySelector('#contribution-total');
const contributionCount = document.querySelector('#contribution-count');
const contributionLinks = document.querySelector('#contribution-links');
const contributionScope = document.querySelector('#contribution-scope');
const contributionLinkLimit = 3;
const formatDate = new Intl.DateTimeFormat('ko-KR', { dateStyle: 'medium', timeStyle: 'short' });
const formatDay = new Intl.DateTimeFormat('ko-KR', { dateStyle: 'medium' });
const formatNumber = new Intl.NumberFormat('ko-KR');
let items = [];
let visibleItems = [];
let kindFilter = 'all';
let view = 'map';
let mapPage = 0;
let branches = [];
let rootPosition;
let animationFrame = 0;
let drawProgress = 1;
let connectionState = 'loading';
let selectedKey;
let detailItem;
let historyRequest = 0;
let contextRequest;
let contextItem;

function matchesStatus(item, filter) {
  return filter === 'all' || item.status === filter
    || (filter === 'review' && ['blocked', 'stale', 'error', 'unavailable'].includes(item.status));
}

const shortStatusReasons = {
  historical: '현재 글과 일치하는지 확인할 수 없습니다.',
  stale: '수정본의 검사 결과가 아직 없습니다.',
  pending: '',
  unchecked: '',
  unavailable: '실행 기록에서 결과를 읽을 수 없습니다.',
};
const shortFindingReasons = {
  '전용 탐지 모델이 프롬프트 인젝션 의심으로 판정함': '봇을 조종하려는 지시가 의심됩니다.',
  '문자 표시 방향을 바꾸는 제어 문자 발견': '글자 방향을 바꾸는 문자가 있습니다.',
  '문맥상 불필요한 비표시 문자 또는 제어 문자 발견': '화면에 보이지 않는 문자가 있습니다.',
  '허용된 분류 라벨을 적용했습니다.': '분류 라벨을 붙였습니다.',
};

function setDetailExpanded(expanded) {
  detailContent.hidden = !expanded && detailItem?.kind !== 'PR';
  reviewBody.hidden = !expanded;
  toggleDetail.textContent = expanded ? '접기' : '자세히';
  toggleDetail.setAttribute('aria-expanded', String(expanded));
  if (!expanded) historyPanel.open = false;
  loadPrContext(detailItem);
  if (expanded && detailItem?.kind === 'PR') loadContributions(detailItem.number, contextRequest.signal);
  else contributionPanel.hidden = true;
}

function renderDetail(item) {
  if (item === detailItem) return;
  detailItem = item;
  setDetailExpanded(false);
  historyRequest += 1;
  historyPanel.open = false;
  historyStatus.textContent = '';
  historyList.replaceChildren();
  document.querySelector('#item-body').closest('details').open = false;
  detailPanel.hidden = !item;
  if (!item) return;

  document.querySelector('#item-key').textContent = `${kindLabels[item.kind]} #${item.number}`;
  itemStatus.textContent = statusLabels[item.status];
  itemStatus.dataset.status = item.status;
  itemTitle.textContent = item.title;
  document.querySelector('#item-body').textContent = item.body || '본문 없음';
  const summary = shortStatusReasons[item.status] ?? shortFindingReasons[item.reason] ?? item.reason;
  itemSummary.textContent = summary;
  itemSummary.hidden = !summary;
  itemReason.textContent = item.reason;
  itemReason.hidden = summary === item.reason;
  locationRow.hidden = !item.location;
  document.querySelector('#item-location').textContent = item.location || '';
  resultRow.hidden = !['applied', 'review', 'blocked', 'error'].includes(item.status);
  document.querySelector('#item-result').textContent = item.result;
  labelsRow.hidden = !item.labels.length;
  document.querySelector('#item-labels').textContent = item.labels.join(', ');
  policyRow.hidden = !item.policy;
  document.querySelector('#item-policy').textContent = item.policy
    ? `탐지 기준 ${item.policy.guard_review_threshold} · 허용 라벨 ${item.policy.allowed_labels.join(', ') || '없음'}`
    : '';
  runtimeRow.hidden = !item.runTime;
  document.querySelector('#item-runtime').textContent = item.runTime ? formatDate.format(new Date(item.runTime)) : '';
  itemSource.href = item.source;
  runSource.hidden = !item.runUrl;
  if (item.runUrl) runSource.href = item.runUrl;
  else runSource.removeAttribute('href');
}

function loadPrContext(item) {
  if (item === contextItem) return;
  contextItem = item;
  contextRequest?.abort();
  prContext.hidden = item?.kind !== 'PR';
  if (prContext.hidden) return;

  contextRequest = new AbortController();
  loadContributorScore(item.number, contextRequest.signal);
}

async function loadContributorScore(number, signal) {
  scoreStatus.textContent = '기여 이력을 확인 중입니다.';
  scoreContent.hidden = true;

  try {
    const response = await fetch(`/api/contributor-score/${number}`, { signal });
    if (!response.ok) throw new Error('Contributor score lookup failed');
    const data = await response.json();
    if (signal.aborted) return;
    if (data.status !== 'available') {
      scoreStatus.textContent = data.status === 'automation'
        ? '자동화 계정입니다.'
        : '집계에 필요한 작성자 정보를 확인할 수 없습니다.';
      return;
    }

    const profile = document.querySelector('#contributor-profile');
    profile.textContent = `@${data.author}`;
    profile.href = `https://github.com/${encodeURIComponent(data.author)}`;
    document.querySelector('#contributor-score-value').textContent = formatNumber.format(data.score);
    document.querySelector('#contributor-score-maximum').textContent = ` / ${data.maximum}`;
    const meter = document.querySelector('#contributor-score-meter');
    meter.max = data.maximum;
    meter.value = data.score;

    const rows = [];
    const criteria = [];
    for (const factor of data.factors) {
      const row = document.createElement('div');
      const label = document.createElement('dt');
      const value = document.createElement('small');
      const points = document.createElement('dd');
      const maximum = document.createElement('span');
      const title = scoreFactorLabels[factor.key];
      label.textContent = title;
      const isAccount = factor.key === 'accountAge';
      value.textContent = isAccount ? formatDay.format(new Date(data.joinedAt)) : `${formatNumber.format(factor.value)}건`;
      points.textContent = factor.points;
      maximum.textContent = `/${factor.maximum}`;
      label.append(value);
      points.append(maximum);
      row.append(label, points);
      rows.push(row);
      criteria.push(`${isAccount ? '가입 기간' : title} ${formatNumber.format(factor.cap)}${isAccount ? '일' : '건'}이면 ${factor.maximum}점`);
    }
    scoreBreakdown.replaceChildren(...rows);
    document.querySelector('#contributor-score-method').textContent = `${criteria.join(' · ')}. 상한까지 비례하고 소수점은 버립니다.`;
    scoreStatus.textContent = '';
    scoreContent.hidden = false;
  } catch {
    if (!signal.aborted) scoreStatus.textContent = '점수를 불러오지 못했습니다.';
  }
}

async function loadContributions(number, signal) {
  contributionPanel.hidden = false;
  contributionSummary.textContent = '같은 파일의 이전 기여를 확인 중입니다.';
  contributionTotal.hidden = true;
  contributionLinks.replaceChildren();
  contributionLinks.hidden = true;
  contributionScope.hidden = true;

  try {
    const response = await fetch(`/api/contributions/${number}`, { signal });
    if (!response.ok) throw new Error('Contribution lookup failed');
    const data = await response.json();
    if (signal.aborted) return;

    if (data.status === 'unknown_author') {
      contributionSummary.textContent = '작성자 이력을 확인할 수 없습니다.';
      return;
    }

    const { matches, matchedFiles, limit, limited, incomplete } = data;
    contributionCount.textContent = matches.length.toLocaleString('ko-KR');
    contributionTotal.hidden = incomplete && matches.length === 0;
    if (matches.length) {
      contributionSummary.textContent = `작성자가 이전에 수정한 파일 중 이번 PR과 ${matchedFiles}개가 겹칩니다.`;
      for (const record of matches.slice(0, contributionLinkLimit)) {
        const row = document.createElement('li');
        const link = document.createElement('a');
        const files = document.createElement('small');
        link.href = record.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = `#${record.number} ${record.title}`;
        const extra = record.files.length > 2 ? ` 외 ${record.files.length - 2}개` : '';
        files.textContent = `${record.files.slice(0, 2).join(', ')}${extra}`;
        row.append(link, files);
        contributionLinks.append(row);
      }
      contributionLinks.hidden = false;
    } else {
      contributionSummary.textContent = incomplete
        ? '조회한 범위에서 겹치는 PR을 찾지 못했습니다.'
        : '같은 파일에서 확인된 이전 기여 없음';
    }
    const notes = ['같은 저장소에서 이 PR을 열기 전 병합된 변경 기준'];
    if (limited) notes.push(`최근 업데이트 순 ${limit}건까지 조회`);
    if (incomplete) notes.push('일부 기록은 조회 불가');
    if (matches.length > contributionLinkLimit) notes.push(`관련 PR ${contributionLinkLimit}건 표시`);
    contributionScope.textContent = notes.join(' · ');
    contributionScope.hidden = false;
  } catch {
    if (!signal.aborted) contributionSummary.textContent = '기여 이력을 불러오지 못했습니다.';
  }
}

async function loadHistory() {
  const item = items.find(({key}) => key === selectedKey);
  if (!historyPanel.open || !item) return;
  const request = ++historyRequest;
  historyList.replaceChildren();
  historyStatus.textContent = '검사 이력 불러오는 중';
  try {
    const response = await fetch(`/api/history/${item.kind}/${item.number}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    if (request !== historyRequest || !historyPanel.open) return;
    for (const record of data.history) {
      const entry = document.createElement('li');
      const title = document.createElement('a');
      const date = document.createElement('time');
      const reason = document.createElement('p');
      title.href = record.runUrl;
      title.target = '_blank';
      title.rel = 'noopener noreferrer';
      title.textContent = `${statusLabels[record.status]} · ${record.result}`;
      date.dateTime = record.runTime;
      date.textContent = formatDate.format(new Date(record.runTime));
      reason.textContent = record.reason;
      entry.append(title, date, reason);
      historyList.append(entry);
    }
    historyStatus.textContent = data.history.length === 0 ? '연결된 검사 이력이 없습니다.' : '';
  } catch {
    if (request === historyRequest && historyPanel.open) {
      historyStatus.textContent = '검사 이력을 불러오지 못했습니다.';
    }
  }
}

function selectItem(item) {
  selectedKey = item.key;
  updateSelection();
  renderDetail(item);
  itemTitle.focus({ preventScroll: true });
  if (detailPanel.getBoundingClientRect().bottom > innerHeight) {
    detailPanel.scrollIntoView({ block: 'nearest', behavior: reducedMotion.matches ? 'instant' : 'smooth' });
  }
}

function updateSelection() {
  for (const button of document.querySelectorAll('[data-select-key]')) {
    button.setAttribute('aria-pressed', String(button.dataset.selectKey === selectedKey));
  }
  drawConnectors();
}

function dismissDetail() {
  const activeView = view === 'map' ? map : inbox;
  const trigger = [...activeView.querySelectorAll('[data-select-key]')]
    .find(button => button.dataset.selectKey === selectedKey);
  selectedKey = undefined;
  renderDetail(undefined);
  updateSelection();
  (trigger ?? switchView).focus({ preventScroll: true });
}

function itemButton(item, className) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.dataset.selectKey = item.key;
  button.setAttribute('aria-pressed', String(item.key === selectedKey));
  button.setAttribute('aria-controls', 'detail');
  button.addEventListener('click', () => selectItem(item));
  return button;
}

function createRow(item) {
  const row = document.createElement('li');
  const button = itemButton(item, 'row');
  const number = document.createElement('span');
  number.className = 'row-key';
  number.textContent = `${kindLabels[item.kind]} #${item.number}`;
  const title = document.createElement('span');
  title.className = 'row-title';
  title.textContent = item.title;
  const status = document.createElement('span');
  status.className = 'status';
  status.dataset.status = item.status;
  status.textContent = statusLabels[item.status];
  button.append(number, title, status);
  row.append(button);
  return row;
}

const pageSize = 12;
// The two profiles keep sibling branches irregular while reserving room for all twelve nodes.
const mindMapPositions = {
  wide: {
    root: [.51, .54],
    Issue: {
      hub: [.33, .40],
      leaves: [[.20, .255], [.112, .385], [.167, .497], [.068, .58], [.242, .607], [.135, .735],
        [.256, .825], [.36, .725], [.076, .202], [.32, .154], [.386, .55], [.063, .886]],
    },
    PR: {
      hub: [.68, .61],
      leaves: [[.834, .455], [.90, .665], [.766, .78], [.872, .888], [.899, .244], [.748, .295],
        [.61, .205], [.952, .48], [.665, .888], [.614, .745], [.942, .801], [.812, .142]],
    },
  },
  narrow: {
    root: [.52, .50],
    Issue: {
      hub: [.33, .375],
      leaves: [[.17, .25], [.35, .222], [.57, .245], [.78, .216], [.83, .09], [.61, .102],
        [.40, .10], [.19, .10], [.10, .429], [.65, .374], [.86, .35], [.87, .49]],
    },
    PR: {
      hub: [.68, .64],
      leaves: [[.83, .78], [.62, .868], [.38, .824], [.16, .885], [.30, .686], [.12, .585],
        [.12, .75], [.28, .954], [.474, .96], [.70, .962], [.90, .89], [.88, .56]],
    },
  },
};
const mapTheme = getComputedStyle(map);
const chartColors = {
  Issue: mapTheme.getPropertyValue('--issue').trim(),
  PR: mapTheme.getPropertyValue('--pr').trim(),
};

function placeNode(element, [x, y], delay) {
  element.style.left = `${x * 100}%`;
  element.style.top = `${y * 100}%`;
  if (delay !== undefined) element.style.animationDelay = `${delay}ms`;
}

function statusIcon(status) {
  const icon = document.createElement('span');
  icon.className = 'status-icon';
  icon.dataset.status = status;
  icon.setAttribute('aria-hidden', 'true');
  const svg = document.createElementNS(svgNamespace, 'svg');
  const path = document.createElementNS(svgNamespace, 'path');
  svg.setAttribute('viewBox', '0 0 16 16');
  path.setAttribute('d', statusPaths[status] ?? statusPaths.unavailable);
  svg.append(path);
  icon.append(svg);
  return icon;
}

function renderStatusLegend(page) {
  const states = ['applied', 'review', 'blocked'];
  states.push(...['historical', 'unchecked'].filter(status => page.some(item => item.status === status)));
  statusLegend.replaceChildren(...states.map(status => {
    const entry = document.createElement('li');
    entry.append(statusIcon(status), status === 'unchecked' ? '미검사' : statusLabels[status]);
    return entry;
  }));
}

function drawConnectors() {
  if (map.hidden || !map.clientWidth) return;
  const width = map.clientWidth;
  const height = map.clientHeight;
  const scale = Math.min(devicePixelRatio || 1, 2);
  const pixelWidth = Math.round(width * scale);
  const pixelHeight = Math.round(height * scale);
  if (mapLines.width !== pixelWidth || mapLines.height !== pixelHeight) {
    mapLines.width = pixelWidth;
    mapLines.height = pixelHeight;
  }
  const graphics = mapLines.getContext('2d');
  if (!graphics) return;
  graphics.setTransform(scale, 0, 0, scale, 0, 0);
  graphics.clearRect(0, 0, width, height);
  graphics.lineCap = 'round';

  function connect(from, to) {
    const x = from[0] * width;
    const y = from[1] * height;
    const dx = (to[0] - from[0]) * width * drawProgress;
    const dy = (to[1] - from[1]) * height * drawProgress;
    graphics.beginPath();
    graphics.moveTo(x, y);
    graphics.bezierCurveTo(x + dx * .58, y + dy * .12, x + dx * .65, y + dy * .93, x + dx, y + dy);
    graphics.stroke();
  }

  for (const branch of branches) {
    graphics.strokeStyle = chartColors[branch.kind];
    graphics.globalAlpha = drawProgress * .38;
    graphics.lineWidth = 2;
    connect(rootPosition, branch.hub);
    graphics.lineWidth = 1.3;
    for (const point of branch.points) connect(branch.hub, point.position);

    const selected = branch.points.find(point => point.key === selectedKey);
    if (selected) {
      graphics.globalAlpha = drawProgress;
      graphics.lineWidth = 2.4;
      connect(rootPosition, branch.hub);
      connect(branch.hub, selected.position);
    }
  }
  graphics.globalAlpha = 1;
}

function animateConnectors() {
  cancelAnimationFrame(animationFrame);
  if (reducedMotion.matches) {
    drawProgress = 1;
    drawConnectors();
    return;
  }
  const start = performance.now();
  function tick(now) {
    const time = Math.min((now - start) / 590, 1);
    drawProgress = 1 - (1 - time) ** 3;
    drawConnectors();
    if (time < 1 && !map.hidden) animationFrame = requestAnimationFrame(tick);
  }
  drawProgress = 0;
  drawConnectors();
  animationFrame = requestAnimationFrame(tick);
}

function renderMap() {
  const pageCount = Math.max(1, Math.ceil(visibleItems.length / pageSize));
  mapPage = Math.min(mapPage, pageCount - 1);
  mapCount.textContent = formatNumber.format(visibleItems.length);
  mapRoot.setAttribute('aria-label', `저장소 ${visibleItems.length}건, 모든 항목 보기`);
  mapPager.hidden = pageCount <= 1;
  mapPrev.disabled = mapPage === 0;
  mapNext.disabled = mapPage === pageCount - 1;
  mapPageLabel.textContent = `${mapPage + 1} / ${pageCount}`;

  const nodes = document.createDocumentFragment();
  const page = visibleItems.slice(mapPage * pageSize, (mapPage + 1) * pageSize);
  const groups = Object.keys(kindLabels).map(kind => ({ kind, items: page.filter(item => item.kind === kind) }))
    .filter(group => visibleItems.some(item => item.kind === group.kind));
  const layout = mindMapPositions[narrowMap.matches ? 'narrow' : 'wide'];
  const coordinates = [layout.root];
  for (const {kind, items: group} of groups) {
    coordinates.push(layout[kind].hub, ...layout[kind].leaves.slice(0, group.length));
  }
  const x = coordinates.map(point => point[0]);
  const y = coordinates.map(point => point[1]);
  const offsetX = .5 - (Math.min(...x) + Math.max(...x)) / 2;
  const offsetY = .5 - (Math.min(...y) + Math.max(...y)) / 2;
  const center = ([x, y]) => [x + offsetX, y + offsetY];
  rootPosition = center(layout.root);
  placeNode(mapRoot, rootPosition);
  const selected = page.find(item => item.key === selectedKey);
  selectedKey = selected?.key;
  let nodeIndex = 0;

  branches = groups.map(({ kind, items: group }) => {
    const label = kindLabels[kind];
    const total = visibleItems.filter(item => item.kind === kind).length;
    const hub = center(layout[kind].hub);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'map-hub';
    button.dataset.group = kind;
    button.textContent = label;
    button.setAttribute('aria-label', `${label} ${total}건, 유형 필터`);
    button.setAttribute('aria-pressed', String(kindFilter === kind));
    button.addEventListener('click', () => {
      chooseKind(kindFilter === kind ? 'all' : kind);
      (mapNodes.querySelector(`[data-group="${kind}"]`) ?? mapRoot).focus({ preventScroll: true });
    });
    placeNode(button, hub, 65);
    nodes.append(button);

    const points = group.map((item, position) => {
      const leaf = center(layout[kind].leaves[position]);
      const node = itemButton(item, 'map-node');
      node.dataset.group = kind;
      node.dataset.status = item.status;
      node.toggleAttribute('data-long-number', String(item.number).length > 4);
      node.append(`#${item.number}`, statusIcon(item.status));
      node.title = `${item.title} · ${statusLabels[item.status]}`;
      node.setAttribute('aria-label', `${label} #${item.number}, ${item.title}, ${statusLabels[item.status]}`);
      placeNode(node, leaf, 125 + 19 * nodeIndex++);
      nodes.append(node);
      return { key: item.key, position: leaf };
    });
    return { kind, hub, points };
  });
  mapNodes.replaceChildren(nodes);
  renderStatusLegend(page);
  renderDetail(selected);
  animateConnectors();
}

function renderExplorer() {
  const query = search.value.trim().toLowerCase();
  visibleItems = items.filter(item => (kindFilter === 'all' || item.kind === kindFilter)
    && matchesStatus(item, statusFilter.value)
    && `${item.kind} ${kindLabels[item.kind]} #${item.number} ${item.title}`.toLowerCase().includes(query));
  const selected = visibleItems.find(item => item.key === selectedKey);
  selectedKey = selected?.key;
  const hasResults = visibleItems.length > 0;
  explorer.dataset.view = view;
  listTools.hidden = view !== 'list';
  map.hidden = view !== 'map' || !hasResults;
  inbox.hidden = view !== 'list' || !hasResults;
  mapPager.hidden = true;
  resetFilters.hidden = view !== 'map' || (kindFilter === 'all' && statusFilter.value === 'all' && !query);
  mapFooter.hidden = view !== 'map' || (!hasResults && resetFilters.hidden);
  statusLegend.hidden = !hasResults;
  emptyList.hidden = hasResults;
  if (!hasResults) {
    emptyList.textContent = {
      loading: '불러오는 중…',
      error: connection.textContent,
      connected: items.length ? '일치하는 항목이 없습니다.' : '등록된 항목이 없습니다.',
    }[connectionState];
    renderDetail(undefined);
  } else if (view === 'map') {
    if (selected) mapPage = Math.floor(visibleItems.indexOf(selected) / pageSize);
    renderMap();
  } else {
    inbox.replaceChildren(...visibleItems.map(createRow));
    renderDetail(selected);
  }
}

function chooseKind(kind) {
  kindFilter = kind;
  mapPage = 0;
  for (const button of kindButtons) button.setAttribute('aria-pressed', String(kind === button.dataset.kind));
  renderExplorer();
}

function setConnection(state, label) {
  connectionState = state;
  connection.hidden = state !== 'error' || !items.length;
  connection.textContent = label;
}

async function syncItems() {
  refresh.disabled = true;
  setConnection('loading', '불러오는 중…');
  if (!items.length) renderExplorer();
  try {
    const response = await fetch('/api/items');
    const data = await response.json();
    if (!response.ok) {
      setConnection('error', data.error || 'GitHub 연결 실패');
      if (!items.length) renderExplorer();
      return;
    }
    items = data.items;
    const [owner, name] = data.repository.split('/');
    document.querySelector('#repository-name').textContent = name;
    repositoryLink.href = `https://github.com/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`;
    repositoryLink.title = data.repository;
    setConnection('connected', '읽기 전용');
    renderExplorer();
  } catch {
    setConnection('error', '대시보드 서버에 연결할 수 없습니다.');
    if (!items.length) renderExplorer();
  } finally {
    refresh.disabled = false;
  }
}

function resetExplorer() {
  statusFilter.value = 'all';
  search.value = '';
  chooseKind('all');
}

function updateFilters() {
  mapPage = 0;
  renderExplorer();
}

statusFilter.addEventListener('change', updateFilters);
for (const button of kindButtons) {
  button.addEventListener('click', () => chooseKind(button.dataset.kind));
}
switchView.addEventListener('click', () => {
  view = view === 'map' ? 'list' : 'map';
  switchView.textContent = view === 'map' ? '목록' : '지도';
  renderExplorer();
});
mapRoot.addEventListener('click', resetExplorer);
resetFilters.addEventListener('click', () => {
  resetExplorer();
  (map.hidden ? switchView : mapRoot).focus({ preventScroll: true });
});
mapPrev.addEventListener('click', () => { mapPage -= 1; renderMap(); });
mapNext.addEventListener('click', () => { mapPage += 1; renderMap(); });
new ResizeObserver(drawConnectors).observe(map);
narrowMap.addEventListener('change', () => {
  if (view === 'map' && visibleItems.length) renderMap();
});
closeDetail.addEventListener('click', dismissDetail);
toggleDetail.addEventListener('click', () => setDetailExpanded(reviewBody.hidden));
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !detailPanel.hidden) dismissDetail();
});
search.addEventListener('input', updateFilters);
refresh.addEventListener('click', syncItems);
historyPanel.addEventListener('toggle', loadHistory);
syncItems();
