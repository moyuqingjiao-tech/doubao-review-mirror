'use strict';
/**
 * H3-1 认证前置态（静态视觉稿）。
 *
 * GPT 裁定：静态认证页面可以画出来，但不能执行真正的登录、配对和令牌操作，
 * 也不能让用户误以为认证已经实现。因此本页只做视觉呈现 + 演示提示：
 *   - 不调用 wx.login，不请求网关，不创建/保存令牌或配对码
 *   - 按钮只弹出「演示态」提示
 * 真实流程属于 H3-2（Mock 登录/配对/会话），需单独授权。
 */
Page({
  data: {
    step: 'login' // login | pair
  },

  setStep(e) {
    this.setData({ step: e.currentTarget.dataset.step });
  },

  demoToast() {
    wx.showToast({
      title: '演示态：H3-1 不执行登录/配对',
      icon: 'none'
    });
  }
});
