'use strict';
/**
 * H3-1 首页（开发演示）：故事列表 + 历史记录 + 空态/加载态/错误态演示。
 * 数据全部来自本地虚拟 JSON；不发起任何网络请求，不做任何本地持久化。
 */
const mockHome = require('../../data/mock_home.json');

Page({
  data: {
    view: 'normal', // normal | loading | empty | error
    stories: [],
    history: []
  },

  onLoad() {
    this.setData({
      stories: mockHome.stories,
      history: mockHome.history
    });
  },

  /** 状态演示：仅切换内存态，不发请求、不落盘。 */
  setView(e) {
    const view = e.currentTarget.dataset.view;
    if (view === 'empty') {
      this.setData({ view: view, stories: [], history: [] });
      return;
    }
    if (view === 'normal') {
      this.setData({ view: view, stories: mockHome.stories, history: mockHome.history });
      return;
    }
    this.setData({ view: view });
  },

  openStory(e) {
    const id = e.currentTarget.dataset.id;
    wx.navigateTo({ url: '/pages/reading/index?story_id=' + id });
  },

  openAttempt(e) {
    const attemptId = e.currentTarget.dataset.id;
    const storyId = e.currentTarget.dataset.story;
    wx.navigateTo({
      url: '/pages/reading/index?story_id=' + storyId + '&attempt_id=' + attemptId
    });
  },

  goAuth() {
    wx.navigateTo({ url: '/pages/auth/index' });
  }
});
