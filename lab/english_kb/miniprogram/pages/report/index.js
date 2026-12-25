'use strict';
/**
 * H3-1 报告页（开发演示，只读）。
 *
 * days 固定三档（GPT 裁定 Q-H3-D）：7 天 / 30 天 / 全部；「全部」对应真实环境不传 days。
 * 本阶段不发起任何请求，数据来自本地虚拟 JSON。
 */
const mockReport = require('../../data/mock_report.json');

const RANGES = [
  { key: '7', label: '近 7 天' },
  { key: '30', label: '近 30 天' },
  { key: 'all', label: '全部' }
];

Page({
  data: {
    view: 'normal', // normal | loading | empty | error
    ranges: RANGES,
    range: '7',
    report: null,
    windowText: '',
    accuracyText: ''
  },

  onLoad() {
    this.applyRange('7');
  },

  applyRange(key) {
    const report = mockReport[key];
    if (!report) {
      this.setData({ view: 'error' });
      return;
    }
    const w = report.window;
    const windowText = w.days
      ? '近 ' + w.days + ' 天（' + w.since + ' ~ ' + w.until + '）'
      : '全部（截至 ' + w.until + '）';
    const ov = report.overview;
    const accuracyText = ov.total > 0 ? String(Math.round(ov.accuracy * 1000) / 10) + '%' : '—';
    this.setData({
      range: key,
      report: report,
      windowText: windowText,
      accuracyText: accuracyText,
      view: 'normal'
    });
  },

  setRange(e) {
    this.applyRange(e.currentTarget.dataset.key);
  },

  setView(e) {
    this.setData({ view: e.currentTarget.dataset.view });
  }
});
