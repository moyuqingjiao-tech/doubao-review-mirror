'use strict';
/**
 * H3-1 开发演示入口。
 *
 * 本阶段边界（GPT 裁定 H3-DESIGN-V1-9a6378a）：
 *   - 仅静态 UI + 虚拟数据；不调用 wx.request，不接 H 网关
 *   - 不调用真实 wx.login，不执行 Mock 登录/配对/令牌流程
 *   - 不使用 wx.setStorage / wx.setStorageSync 等任何本地持久化
 *   - 不使用真实儿童数据，不部署公网
 */
App({
  globalData: {
    stage: 'H3-1',
    demo: true,
    note: '开发演示：虚拟数据，未接入网关，登录/配对/令牌均未实现'
  },
  onLaunch() {
    // H3-1 不做任何网络请求、不写本地存储、不申请权限
  }
});
