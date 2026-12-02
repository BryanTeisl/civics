(function () {
  "use strict";

  var statesBoot = null;
  var stateShardCache = {};

  function fetchJson(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status + " for " + url);
      return r.json();
    });
  }

  function loadStatesBoot() {
    if (statesBoot) return Promise.resolve(statesBoot);
    return fetchJson("geo/us_states.geojson").then(function (fc) {
      statesBoot = fc;
      return fc;
    });
  }

  function findStateAtPoint(lat, lng, fc) {
    if (!window.turf || !fc || !fc.features) return null;
    var pt = window.turf.point([lng, lat]);
    for (var i = 0; i < fc.features.length; i++) {
      try {
        if (window.turf.booleanPointInPolygon(pt, fc.features[i])) {
          return fc.features[i].properties || null;
        }
      } catch (_) {}
    }
    return null;
  }

  function loadStateShard(stateAbbr) {
    var key = String(stateAbbr || "").toLowerCase();
    if (stateShardCache[key]) return Promise.resolve(stateShardCache[key]);
    return Promise.all([
      fetchJson("geo/states/" + key + ".geojson"),
      fetchJson("data/states/" + key + "_index.json").catch(function () { return { jurisdictions: [] }; })
    ]).then(function (pair) {
      stateShardCache[key] = { geo: pair[0], index: pair[1] };
      return stateShardCache[key];
    });
  }

  function resolvePoint(lat, lng) {
    return loadStatesBoot().then(function (boot) {
      var st = findStateAtPoint(lat, lng, boot);
      if (!st || !st.state) return { state: null, matches: [] };
      return loadStateShard(st.state).then(function (shard) {
        var pt = window.turf.point([lng, lat]);
        var matches = [];
        var feats = (shard.geo && shard.geo.features) || [];
        for (var i = 0; i < feats.length; i++) {
          try {
            if (window.turf.booleanPointInPolygon(pt, feats[i])) {
              matches.push(feats[i].properties);
            }
          } catch (_) {}
        }
        return { state: st, matches: matches };
      });
    });
  }

  window.CivicPulseGeo = {
    loadStatesBoot: loadStatesBoot,
    loadStateShard: loadStateShard,
    resolvePoint: resolvePoint
  };
})();
