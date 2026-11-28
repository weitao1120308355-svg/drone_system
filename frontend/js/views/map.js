// ============ ⑥ 事件定位 · 底图和事件点位 ============
import { api } from '../api.js';
import { eventSummary, openEventDetail } from '../event.js';
import { esc, errBox, fmtTime } from '../ui.js';

const TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
const TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
const DEFAULT_CENTER = [35, 105];
const DEFAULT_ZOOM = 4;
const CATCOLOR = { car:'#4c9fff', truck:'#2dd4bf', person:'#f5a623', 'Road cracks':'#f0574d', 'Road signs':'#a78bfa', trash:'#34d399' };
const fallback = ['#4c9fff','#2dd4bf','#f5a623','#f0574d','#a78bfa','#647688','#34d399'];

const mapViewport = `
<div class="map-wrap">
  <div class="map-surface" role="region" aria-label="事件地图"></div>
  <div class="map-messages">
    <div class="map-message map-status" role="status">正在加载底图…</div>
    <div class="map-message map-empty" hidden>暂无定位事件</div>
  </div>
</div>`;

const mapLegend = '<div class="map-legend" hidden></div>';

export const eventMapPanel = `<div class="event-map">${mapViewport}${mapLegend}</div>`;

export const skeleton = `
<div class="view-head map-heading">
  <div>
    <h1 class="view-title">事件地图</h1>
    <p class="view-desc">查看最近 200 条巡检事件的位置</p>
  </div>
</div>
<div class="event-map map-workspace">
  <div class="map-main">
    <div class="map-toolbar">
      <div class="map-overview" role="status">
        <span class="map-overview-label">已定位</span>
        <span class="map-overview-count"><strong id="mp-located">—</strong> / <span id="mp-total">—</span></span>
        <progress id="mp-coverage" class="map-coverage" aria-label="已定位事件占比" hidden></progress>
      </div>
      <button type="button" id="mp-fit" class="btn sm map-fit" disabled><span class="map-fit-icon" aria-hidden="true"></span>回到点位</button>
    </div>
    ${mapViewport}
    <div class="map-footer">
      ${mapLegend}
      <span class="map-reference" title="地图坐标系">WGS84</span>
    </div>
  </div>
  <aside class="map-inspector" aria-labelledby="mp-points-title">
    <div class="map-inspector-head">
      <div class="map-inspector-title"><h2 id="mp-points-title">事件点位</h2><span id="mp-visible" class="map-result-count" aria-live="polite">—</span></div>
      <select id="mp-category" class="input map-category" aria-label="筛选事件类别" disabled><option value="">全部类别</option></select>
    </div>
    <div class="map-points" id="mp-points"><div class="map-points-message">正在读取事件…</div></div>
    <div class="map-selection" id="mp-selection" hidden>
      <div class="map-selection-info">
        <div id="mp-selected-title" class="map-selection-title"></div>
        <div id="mp-selected-coords" class="map-selection-coords"></div>
      </div>
      <button type="button" id="mp-detail" class="btn sm">查看详情</button>
    </div>
  </aside>
</div>`;

export async function mount(el){
  const categorySelect = el.querySelector('#mp-category');
  const pointList = el.querySelector('#mp-points');
  const visibleCount = el.querySelector('#mp-visible');
  const selection = el.querySelector('#mp-selection');
  const selectedTitle = el.querySelector('#mp-selected-title');
  const selectedCoords = el.querySelector('#mp-selected-coords');
  const fitButton = el.querySelector('#mp-fit');
  let locatedEvents = [];
  let displayedEvents = [];
  let selectedEvent = null;
  const eventMap = createEventMap(el.querySelector('.event-map'), selectPoint);

  function selectPoint(event, focus = false){
    selectedEvent = event || null;
    eventMap.selectEvent(selectedEvent?.id, focus);
    for (const button of pointList.querySelectorAll('.map-point')){
      const active = !!selectedEvent && button.dataset.eventId === String(selectedEvent.id);
      button.setAttribute('aria-pressed', String(active));
    }
    selection.hidden = !selectedEvent;
    if (!selectedEvent) return;
    selectedTitle.textContent = `${eventCategory(selectedEvent)} · #${selectedEvent.id}`;
    selectedCoords.textContent = `${selectedEvent.lat.toFixed(5)}, ${selectedEvent.lon.toFixed(5)}`;
  }

  function renderPoints(){
    const category = categorySelect.value;
    displayedEvents = category ? locatedEvents.filter(event => eventCategory(event) === category) : locatedEvents;
    eventMap.setEvents(displayedEvents, category);
    visibleCount.textContent = `${displayedEvents.length} 条`;
    fitButton.disabled = displayedEvents.length === 0;
    pointList.innerHTML = displayedEvents.length ? displayedEvents.map(pointRow).join('') :
      '<div class="map-points-message">暂无带坐标的巡检事件</div>';
    pointList.scrollTop = 0;
    selectPoint(displayedEvents[0]);
  }

  categorySelect.onchange = renderPoints;
  pointList.onclick = action => {
    const button = action.target.closest('.map-point');
    if (!button) return;
    const event = displayedEvents.find(candidate => String(candidate.id) === button.dataset.eventId);
    if (event) selectPoint(event, true);
  };
  fitButton.onclick = eventMap.fitEvents;
  el.querySelector('#mp-detail').onclick = () => openEventDetail(selectedEvent);

  try {
    const events = await api.getEvents();
    if (!el.isConnected){
      eventMap.destroy();
      return;
    }
    locatedEvents = getLocatedEvents(events);
    el.querySelector('#mp-located').textContent = locatedEvents.length;
    el.querySelector('#mp-total').textContent = events.length;
    const coverage = el.querySelector('#mp-coverage');
    coverage.max = Math.max(1, events.length);
    coverage.value = locatedEvents.length;
    coverage.hidden = events.length === 0;
    categorySelect.innerHTML = `<option value="">全部类别（${locatedEvents.length}）</option>` +
      countCategories(locatedEvents).map(([category, count]) =>
        `<option value="${esc(category)}">${esc(category)}（${count}）</option>`).join('');
    categorySelect.disabled = locatedEvents.length === 0;
    renderPoints();
  } catch (error) {
    pointList.innerHTML = errBox(error);
  }
  return eventMap.destroy;
}

function getLocatedEvents(events){
  return events.filter(event => Number.isFinite(event.lat) && Number.isFinite(event.lon) &&
    Math.abs(event.lat) <= 90 && Math.abs(event.lon) <= 180 && (event.lat !== 0 || event.lon !== 0));
}

function eventCategory(event){
  return event.category || '未知';
}

function countCategories(events){
  const counts = new Map();
  for (const event of events){
    const category = eventCategory(event);
    counts.set(category, (counts.get(category) || 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1]);
}

function pointRow(event){
  const category = eventCategory(event);
  const time = fmtTime(event.timestamp);
  const compactTime = time.replace(/^\d{4}年(\d{2})月(\d{2})日/, '$1-$2 ');
  const summary = eventSummary(event);
  return `<button type="button" class="map-point" data-event-id="${esc(event.id)}" aria-pressed="false">
    <span class="map-point-symbol" style="--category-color:${categoryColor(category)}" aria-hidden="true"></span>
    <span class="map-point-text">
      <span class="map-point-heading"><strong>${esc(category)}</strong><span>#${esc(event.id)}</span></span>
      <span class="map-point-time" title="${esc(time)}">${esc(compactTime)}</span>
      ${summary.missing ? '' : `<span class="map-point-summary">${esc(summary.text)}</span>`}
    </span>
    <span class="map-point-chevron" aria-hidden="true"></span>
  </button>`;
}

function categoryColor(category){
  return Object.hasOwn(CATCOLOR, category) ? CATCOLOR[category] : fallback[category.length % fallback.length];
}

export function createEventMap(el, onPointClick){
  const surface = el.querySelector('.map-surface');
  const status = el.querySelector('.map-status');
  const empty = el.querySelector('.map-empty');
  const legend = el.querySelector('.map-legend');
  const leaflet = window.L;
  if (!leaflet){
    status.textContent = '地图组件加载失败，请刷新页面';
    return { setEvents: () => 0, selectEvent(){}, fitEvents(){}, setDroneTrack(){}, setDronePosition(){}, destroy(){} };
  }

  const map = leaflet.map(surface, {
    scrollWheelZoom: true,
    zoomControl: false,
    zoomAnimation: false,
    minZoom: 2,
    maxZoom: 19,
  });
  leaflet.control.zoom({ zoomInTitle: '放大地图', zoomOutTitle: '缩小地图' }).addTo(map);
  leaflet.control.scale({ imperial: false }).addTo(map);
  map.attributionControl.setPrefix(false);
  const tiles = leaflet.tileLayer(TILE_URL, { maxZoom: 19, attribution: TILE_ATTRIBUTION });
  let loadedTiles = 0;
  let tileTimeout;
  function showTileError(){
    if (loadedTiles) return;
    status.textContent = '底图加载失败，请检查网络连接';
    status.hidden = false;
  }
  tiles.on('loading', () => {
    loadedTiles = 0;
    clearTimeout(tileTimeout);
    tileTimeout = setTimeout(showTileError, 10000);
  });
  tiles.on('tileload', () => {
    loadedTiles += 1;
    clearTimeout(tileTimeout);
    status.hidden = true;
  });
  tiles.on('load', () => {
    clearTimeout(tileTimeout);
    showTileError();
  });
  tiles.addTo(map);
  map.setView(DEFAULT_CENTER, DEFAULT_ZOOM, { animate: false });

  const markers = leaflet.layerGroup().addTo(map);
  const markersById = new Map();
  let latestEvents = new Map();
  let eventBounds = null;
  let selectedId;
  let lastPositions = '';
  let lastScope = null;
  let droneMarker = null;
  let droneTrackLine = null;
  let drawnTrack = null;
  let drawnTrackLength = 0;

  function renderMarkers(events){
    markers.clearLayers();
    markersById.clear();
    for (const event of events){
      const category = eventCategory(event);
      const color = categoryColor(category);
      const icon = leaflet.divIcon({
        className: 'map-event-marker',
        html: `<span style="background:${color}"></span>`,
        iconSize: [14, 14],
      });
      const marker = leaflet.marker([event.lat, event.lon], { icon, title: `${category} #${event.id}` })
        .bindTooltip(`<div class="mt-c">${esc(category)} #${esc(event.id)}</div>
          <div class="mt-m">${event.lat.toFixed(5)}, ${event.lon.toFixed(5)}</div>
          <div class="mt-m">${event.timestamp ? fmtTime(event.timestamp) : ''}</div>`,
        { className: 'event-map-tooltip' })
        .on('click', () => {
          const currentEvent = latestEvents.get(event.id);
          if (onPointClick) onPointClick(currentEvent);
          openEventDetail(currentEvent);
        })
        .addTo(markers);
      markersById.set(event.id, marker);
    }
    legend.hidden = events.length === 0;
    legend.innerHTML = countCategories(events).map(([category, count]) =>
      `<div class="lg" style="--category-color:${categoryColor(category)}">
        <span class="sw" aria-hidden="true"></span>
        <span class="map-legend-label">${esc(category)}</span>
        <span class="map-legend-count">${count}</span>
      </div>`
    ).join('');
  }

  function selectEvent(id, focus = false){
    const previous = markersById.get(selectedId);
    if (previous){
      previous.getElement()?.classList.remove('is-selected');
      previous.setZIndexOffset(0);
      previous.closeTooltip();
    }
    selectedId = id;
    const marker = markersById.get(id);
    if (!marker) return;
    marker.getElement()?.classList.add('is-selected');
    marker.setZIndexOffset(1000);
    if (focus) map.panTo(marker.getLatLng(), { animate: false });
  }

  function fitEvents(){
    const bounds = leaflet.latLngBounds([]);
    if (eventBounds) bounds.extend(eventBounds);
    if (droneTrackLine) bounds.extend(droneTrackLine.getBounds());
    if (bounds.isValid()) map.fitBounds(bounds, { maxZoom: 17, padding: [30, 30], animate: false });
    else map.setView(DEFAULT_CENTER, DEFAULT_ZOOM, { animate: false });
  }

  function setDroneTrack(points){
    if (!points.length){
      droneTrackLine?.remove();
      droneTrackLine = null;
    } else if (!droneTrackLine){
      droneTrackLine = leaflet.polyline(points, {
        className: 'map-drone-track', color: '#007f75', weight: 4, opacity: .95, interactive: false,
      }).addTo(map);
    } else if (points !== drawnTrack){
      droneTrackLine.setLatLngs(points);
    } else if (points.length > drawnTrackLength){
      for (const point of points.slice(drawnTrackLength)) droneTrackLine.addLatLng(point);
    }
    drawnTrack = points;
    drawnTrackLength = points.length;
  }

  function setDronePosition(position){
    if (!position){
      if (droneMarker){
        droneMarker.remove();
        droneMarker = null;
        map.options.scrollWheelZoom = true;
        fitEvents();
      }
      return;
    }

    const coordinates = [position.lat, position.lon];
    if (!droneMarker){
      const icon = leaflet.divIcon({
        className: 'map-drone-marker',
        html: '<span class="map-drone-icon" role="img" aria-label="无人机当前位置"><i></i><i></i><i></i><i></i><b></b></span>',
        iconSize: [36, 36],
      });
      droneMarker = leaflet.marker(coordinates, { icon, interactive:false, keyboard:false, zIndexOffset:1600 }).addTo(map);
      map.options.scrollWheelZoom = 'center';
      map.setView(coordinates, Math.max(17, map.getZoom()), { animate:false });
      return;
    }
    droneMarker.setLatLng(coordinates);
    map.panTo(coordinates, { animate:false });
  }

  function setEvents(rows, scope = ''){
    const events = getLocatedEvents(rows);
    const hadEvents = latestEvents.size > 0;
    latestEvents = new Map(events.map(event => [event.id, event]));
    empty.hidden = events.length > 0;

    // 只有点位变化才重画，分析结果更新时保留用户当前的缩放和位置。
    const positions = JSON.stringify(events.map(event => [event.id, event.lat, event.lon, event.category]));
    const positionsChanged = positions !== lastPositions;
    if (positionsChanged){
      renderMarkers(events);
      // 图例的出现或隐藏会改变实时地图的高度，Leaflet 需要重新测量容器。
      map.invalidateSize({ animate:false });
      lastPositions = positions;
    }
    const scopeChanged = lastScope !== scope;
    lastScope = scope;
    eventBounds = events.length ? leaflet.latLngBounds(events.map(event => [event.lat, event.lon])) : null;
    const newPointsOutsideView = eventBounds && positionsChanged && !map.getBounds().contains(eventBounds);
    if (!droneMarker && (scopeChanged || (eventBounds && !hadEvents) || newPointsOutsideView)) fitEvents();
    return events.length;
  }

  return {
    setEvents,
    selectEvent,
    fitEvents,
    setDroneTrack,
    setDronePosition,
    destroy(){
      clearTimeout(tileTimeout);
      // Leaflet 1.9.4 移除滚轮监听时不会清理已排队的缩放回调。
      clearTimeout(map.scrollWheelZoom._timer);
      map.remove();
    },
  };
}
