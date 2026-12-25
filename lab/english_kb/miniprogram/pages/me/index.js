'use strict';
/**
 * H3-1 我的页（开发演示，只读）。
 *
 * 只展示家长可读配置（GPT 裁定 Q-H3-E）：头像、主题、伙伴、星星、星星规则。
 * 不展示孩子编号等内部技术标识；不提供任何保存/修改入口；不发起请求、不落盘。
 */
const mockProfile = require('../../data/mock_profile.json');

const AVATAR_LABELS = { avatar_fox: '小狐狸' };
const THEME_LABELS = { theme_sky: '晴空蓝' };
const COMPANION_LABELS = { companion_owl: '猫头鹰老师' };

Page({
  data: {
    view: 'normal', // normal | loading | empty | error
    rows: []
  },

  onLoad() {
    this.setData({
      rows: [
        { key: 'avatar', label: '头像', value: AVATAR_LABELS[mockProfile.avatar_id] || mockProfile.avatar_id },
        { key: 'theme', label: '主题', value: THEME_LABELS[mockProfile.theme_id] || mockProfile.theme_id },
        { key: 'companion', label: '伙伴', value: COMPANION_LABELS[mockProfile.companion_id] || mockProfile.companion_id },
        { key: 'stars', label: '星星', value: String(mockProfile.stars) },
        { key: 'star_rule', label: '星星规则', value: mockProfile.star_rule },
        { key: 'updated_at', label: '更新时间', value: mockProfile.updated_at }
      ]
    });
  },

  setView(e) {
    this.setData({ view: e.currentTarget.dataset.view });
  },

  goAuth() {
    wx.navigateTo({ url: '/pages/auth/index' });
  }
});
