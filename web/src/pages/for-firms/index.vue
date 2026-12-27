<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton } from 'naive-ui'

const ICP_LICENSE = '浙ICP备2025195764号-7'
const PSB_RECORD = '浙公网安备 33011002020894号'
const PSB_RECORD_URL = 'https://beian.mps.gov.cn/#/query/webSearch?code=33011002020894'

const router = useRouter()
const isLoggedIn = computed(() => Boolean(localStorage.getItem('auth_token')))
const mobileMenuOpen = ref(false)

function scrollToSection(hash: string) {
  mobileMenuOpen.value = false
  const el = document.querySelector(hash)
  if (el) {
    const top = el.getBoundingClientRect().top + window.scrollY - 64
    window.scrollTo({ top, behavior: 'smooth' })
  }
}

function goFirmWorkbench() {
  mobileMenuOpen.value = false
  if (isLoggedIn.value) {
    router.push('/firm')
  } else {
    router.push('/login?redirect=/firm')
  }
}

const steps = [
  {
    num: '01',
    icon: 'ri-smartphone-line',
    title: '老板 10 秒标流水，拿回真实业务背景',
    desc: '告诉老板：不是帮会计干活，而是自动替他生成看得懂的经营账、省掉手工 Excel。流水用途自然回流，告别月底微信反复追问。',
    points: ['银行/微信流水自动汇总', 'AI 预归类，老板点选确认', '个人垫付同步留痕'],
  },
  {
    num: '02',
    icon: 'ri-team-line',
    title: '会计在 /firm 集中审账关账',
    desc: '单套账合规做完不记两遍。多客户账套集中在 /firm 看板核对异常、复核分录并关账，底层严格遵循《小企业会计准则》。',
    points: ['多户进度与异常一屏可见', 'AI 起草 + 主办会计审账把关', '标准科目与凭证明细留痕'],
  },
  {
    num: '03',
    icon: 'ri-file-chart-line',
    title: '月底一键交付《一页纸经营与税负月报》',
    desc: '不用会计手工用 Excel 拼表。关账后一键生成老板看得懂的一页纸月报，先从 5–10 家重点老客试跑，稳住续费、自然切出经营代账升级档。',
    points: ['真实净利与可用现金一目了然', '免税 / 低税临界点进度预警', '0 迁移成本，重点老客增量切入'],
  },
]

const trustPoints = [
  {
    icon: 'ri-git-branch-line',
    title: '不用一上来全量搬家',
    desc: '单户凭证账表全合规、不用记两遍；先挑 5–10 家重点老客独立试跑，跑顺后再逐步替换传统软件。',
  },
  {
    icon: 'ri-shield-check-line',
    title: '按户隔离，数据不锁客',
    desc: '企业账套按主体行级隔离，严格遵循《小企业会计准则》，凭证、报表与原始单据随时可全量导出。',
  },
  {
    icon: 'ri-user-star-line',
    title: '人机双签，专业仍由你把关',
    desc: 'AI 负责流水归集与月报整理，不做“全自动零人工”噱头；审账、筹划沟通与客户关系始终握在机构手里。',
  },
]
</script>

<template>
  <div class="firms-page">
    <!-- 顶部吸顶导航 -->
    <header class="site-nav">
      <div class="nav-inner">
        <a class="nav-brand" href="/landing" @click.prevent="router.push('/landing')">
          <img src="/solo-logo.png" alt="梭罗记账" class="nav-logo" />
          <span class="nav-brand-text">
            <b>梭罗记账</b>
            <span class="nav-sub">SoloBooks · 财税协同</span>
          </span>
        </a>

        <nav class="nav-links">
          <a href="#compare" @click.prevent="scrollToSection('#compare')">交付对比</a>
          <a href="#workflow" @click.prevent="scrollToSection('#workflow')">三端协同</a>
          <a href="#contact" @click.prevent="scrollToSection('#contact')">试跑合作</a>
          <a href="/landing" @click.prevent="router.push('/landing')">小微老板版</a>
        </nav>

        <div class="nav-actions">
          <NButton type="primary" size="small" class="desktop-action-btn" @click="goFirmWorkbench">
            {{ isLoggedIn ? '进入 /firm 工作台' : '登录 /firm 工作台' }}
          </NButton>
          <button
            class="mobile-menu-btn"
            :aria-label="mobileMenuOpen ? '关闭导航菜单' : '打开导航菜单'"
            @click="mobileMenuOpen = !mobileMenuOpen"
          >
            <i :class="mobileMenuOpen ? 'ri-close-line' : 'ri-menu-line'" />
          </button>
        </div>
      </div>

      <Transition name="fade">
        <div v-if="mobileMenuOpen" class="mobile-drawer-backdrop" @click="mobileMenuOpen = false">
          <div class="mobile-drawer" @click.stop>
            <a href="#compare" @click.prevent="scrollToSection('#compare')">交付对比</a>
            <a href="#workflow" @click.prevent="scrollToSection('#workflow')">三端协同</a>
            <a href="#contact" @click.prevent="scrollToSection('#contact')">试跑合作</a>
            <a href="/landing" @click.prevent="mobileMenuOpen = false; router.push('/landing')">返回小微老板版</a>
            <button class="mobile-cta-btn" @click="goFirmWorkbench">
              {{ isLoggedIn ? '进入 /firm 工作台' : '登录 /firm 工作台' }}
            </button>
          </div>
        </div>
      </Transition>
    </header>

    <!-- 第 1 屏：错位破冰 Hero -->
    <section class="hero">
      <div class="hero-inner">
        <div class="hero-pill">
          <i class="ri-building-2-line" />
          <span>精品财税工作室 · 经营代账升级方案</span>
        </div>

        <h1 class="hero-title">
          跳出低价报税内卷，<br class="br-mobile" />
          <span class="title-highlight">让老板看懂你的专业。</span>
        </h1>

        <p class="hero-subline">不用一上来全量搬家，先挑 5–10 家重点老客单套账跑通经营代账。</p>

        <p class="hero-sub">
          自动化低价代账已卷到 300–600 元/年，常规有票代账（小规模 1,500–3,000 元/年、一般纳税人 4,000–6,000 元/年）如果月底只发一句「已报税」，续费最容易挨砍价。梭罗补齐「老板 10 秒标流水 + 一页纸经营与税负月报」交付层，帮你稳住续费、做出高粘性的经营代账升级档。
        </p>

        <div class="hero-cta">
          <button class="primary-cta-btn" @click="scrollToSection('#contact')">
            <span>领取月报样板与沟通话术</span>
            <span class="btn-arrow"><i class="ri-arrow-right-line" /></span>
          </button>
          <button class="secondary-cta-btn" @click="goFirmWorkbench">
            <i class="ri-dashboard-line" />
            <span>登录 /firm 财税工作台</span>
          </button>
        </div>

        <div class="hero-metrics">
          <div class="metric-item">
            <b>0 迁移成本</b>
            <span>凭证账表全合规 · 不记两遍账</span>
          </div>
          <div class="metric-divider" />
          <div class="metric-item">
            <b>5–10 家起试</b>
            <span>先选重点老客增量验证</span>
          </div>
          <div class="metric-divider" />
          <div class="metric-item">
            <b>1 页纸交付</b>
            <span>老板看得懂，续费不砍价</span>
          </div>
        </div>
      </div>
    </section>

    <!-- 第 2 屏：视觉对比（本月已报税 vs 一页纸经营与税负月报） -->
    <section id="compare" class="section section-compare">
      <div class="section-inner">
        <div class="section-top">
          <p class="section-tag">交付对比</p>
          <h2 class="section-headline">月底发什么给老板，决定了续费谈价权</h2>
          <p class="section-subtitle">
            同样认真做完了账，老板看不到背后工作量，就只能拿低价机构跟你比价格。
          </p>
        </div>

        <div class="compare-grid">
          <!-- 左卡：传统交付 -->
          <div class="delivery-card legacy-card">
            <div class="delivery-head">
              <span class="delivery-badge legacy">传统月底交付</span>
              <h3>微信群发一句「已报税」</h3>
            </div>

            <div class="wechat-mock">
              <div class="wechat-msg">
                <div class="wx-avatar">会</div>
                <div class="wx-bubble">
                  <p>王总，本月增值税和个税都已申报完成，无税款，申报回执见附件 PDF，请查收。</p>
                  <span class="wx-file"><i class="ri-file-pdf-2-line" /> 2026年11月纳税申报表回执.pdf</span>
                </div>
              </div>
              <div class="wechat-msg boss">
                <div class="wx-bubble boss-bubble">
                  <p>好的，辛苦。</p>
                </div>
                <div class="wx-avatar boss-av">王</div>
              </div>
            </div>

            <ul class="delivery-notes">
              <li><i class="ri-close-circle-line" />老板看不懂资产负债表与申报表，对会计服务近乎零感知</li>
              <li><i class="ri-close-circle-line" />只抄发票不碰流水，老板仍要自己用 Excel 另记手工账</li>
              <li><i class="ri-close-circle-line" />到了年底续费，客户拿 300–600 元/年的低价广告来砍价</li>
            </ul>
          </div>

          <!-- 右卡：一页纸月报样板 -->
          <div class="delivery-card solo-card">
            <div class="delivery-head">
              <span class="delivery-badge solo">梭罗协同交付样板</span>
              <h3>《一页纸经营与税负月报》</h3>
            </div>

            <div class="report-mock">
              <div class="report-header">
                <div>
                  <b>星辰设计工作室 · 2026年11月经营与税负月报</b>
                  <span>由合作财税团队审账签发 · 遵循《小企业会计准则》</span>
                </div>
                <span class="report-tag">已关账</span>
              </div>

              <div class="report-kpis">
                <div class="r-kpi">
                  <span>本月真实净利</span>
                  <b class="text-income">¥48,620</b>
                </div>
                <div class="r-kpi">
                  <span>公户可用活钱</span>
                  <b>¥192,400</b>
                </div>
                <div class="r-kpi">
                  <span>老板垫付未报</span>
                  <b class="text-warning">¥14,850</b>
                </div>
              </div>

              <div class="threshold-box">
                <div class="threshold-head">
                  <span>本季小规模免税临界点（30 万）</span>
                  <b>已用 ¥248,000 / 剩余 ¥52,000</b>
                </div>
                <div class="threshold-bar">
                  <div class="threshold-fill" style="width: 82.6%" />
                </div>
                <p class="threshold-tip">
                  <i class="ri-information-line" />
                  12 月开票额请控制在 ¥5.2 万以内，可合法继续享受季度免征增值税。
                </p>
              </div>

              <div class="report-alerts">
                <div class="r-alert">
                  <i class="ri-checkbox-circle-line" />
                  <span>已归集个人卡垫付设备与差旅 6 笔（¥14,850），附发票入账，避免多交所得税。</span>
                </div>
                <div class="r-alert">
                  <i class="ri-shield-check-line" />
                  <span>公私往来已核清，无大额股东借款挂账风险。</span>
                </div>
              </div>
            </div>

            <ul class="delivery-notes solo-notes">
              <li><i class="ri-check-line" />老板一眼看懂真赚多少、还能花多少、会不会多交冤枉税</li>
              <li><i class="ri-check-line" />专业价值可视化，续费不再被动挨砍，自然拉开服务档次</li>
            </ul>
          </div>
        </div>
      </div>
    </section>

    <!-- 第 3 屏：三端协同机制 -->
    <section id="workflow" class="section section-workflow">
      <div class="section-inner">
        <div class="section-top">
          <p class="section-tag">三端协同</p>
          <h2 class="section-headline">既拿回业务背景，又不用会计手工拼月报</h2>
          <p class="section-subtitle">
            解决精品财税团队的两个卡点：老板不配合给背景、以及人工做 40 份月报根本画不过来。
          </p>
        </div>

        <div class="steps-grid">
          <div v-for="step in steps" :key="step.num" class="step-card">
            <div class="step-head">
              <div class="step-icon"><i :class="step.icon" /></div>
              <span class="step-num">{{ step.num }}</span>
            </div>
            <h3>{{ step.title }}</h3>
            <p>{{ step.desc }}</p>
            <div class="step-points">
              <span v-for="pt in step.points" :key="pt" class="step-point">
                <i class="ri-check-line" />{{ pt }}
              </span>
            </div>
          </div>
        </div>

        <div class="trust-row">
          <div v-for="item in trustPoints" :key="item.title" class="trust-item">
            <i :class="item.icon" />
            <div>
              <b>{{ item.title }}</b>
              <p>{{ item.desc }}</p>
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 第 4 屏：合作试跑收口 + 页脚 -->
    <section id="contact" class="section-contact">
      <div class="section-inner">
        <div class="contact-card">
          <div class="contact-left">
            <span class="contact-tag">0 迁移成本 · 先试跑 5–10 户</span>
            <h2>领取《一页纸月报》样板与老客升级话术</h2>
            <p class="contact-desc">
              微信扫码添加创始人交流，回复 <b>「月报」</b> 免费获取高清月报样板与续费沟通话术包；如需用 5–10 家重点老客实测 `/firm` 三端协同，我们 1 对 1 协助开通试跑。
            </p>
            <div class="contact-actions">
              <button class="primary-cta-btn" @click="goFirmWorkbench">
                <span>直接登录 /firm 工作台</span>
                <span class="btn-arrow"><i class="ri-arrow-right-line" /></span>
              </button>
              <button class="secondary-cta-btn" @click="router.push('/landing')">
                <span>查看小微老板端官网</span>
              </button>
            </div>
          </div>

          <div class="contact-right">
            <div class="qr-card">
              <img src="/wechat-beta-qr.png" alt="微信扫码领取一页纸月报样板与沟通话术" class="qr-img" />
              <div class="qr-caption">
                <b>微信扫码 · 回复「月报」</b>
                <span>领取样板 + 沟通话术 / 申请机构试跑</span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <footer class="site-footer">
        <div class="section-inner footer-inner">
          <div class="footer-brand">
            <img src="/solo-logo.png" alt="梭罗记账" class="footer-logo" />
            <div>
              <b>梭罗记账 SoloBooks</b>
              <p>不做糊涂账，合规用梭罗 · 严格遵循《小企业会计准则》，数据按户隔离可全量导出。</p>
            </div>
          </div>
          <nav class="footer-nav">
            <a href="/landing" @click.prevent="router.push('/landing')">小微老板版</a>
            <a href="/free" @click.prevent="router.push('/free')">免费说明</a>
            <a href="/agreement" target="_blank">服务协议</a>
            <a href="/privacy" target="_blank">隐私政策</a>
            <a href="/login?redirect=/firm" @click.prevent="goFirmWorkbench">进入 /firm</a>
          </nav>
        </div>
        <div class="section-inner footer-sub">
          <span>© {{ new Date().getFullYear() }} 芥子星辰（杭州）智能科技 · 梭罗记账 SoloBooks</span>
          <div class="footer-filings">
            <a v-if="ICP_LICENSE" href="https://beian.miit.gov.cn" target="_blank" rel="noreferrer">{{ ICP_LICENSE }}</a>
            <a v-if="PSB_RECORD" :href="PSB_RECORD_URL" target="_blank" rel="noreferrer">{{ PSB_RECORD }}</a>
          </div>
        </div>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.firms-page {
  min-height: 100vh;
  background: var(--solo-bg-page);
  color: var(--solo-text-primary);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Noto Sans SC", sans-serif;
}

/* 顶部导航 */
.site-nav {
  position: sticky;
  top: 0;
  z-index: 100;
  height: 56px;
  background: var(--solo-bg-card);
  border-bottom: 1px solid var(--solo-border);
}

.nav-inner {
  max-width: 1120px;
  height: 100%;
  margin: 0 auto;
  padding: 0 20px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}

.nav-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  text-decoration: none;
  flex-shrink: 0;
}

.nav-logo {
  width: 30px;
  height: 30px;
  display: block;
}

.nav-brand-text {
  display: flex;
  flex-direction: column;
}

.nav-brand-text b {
  font-size: 14.5px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.15;
}

.nav-sub {
  font-size: 10px;
  color: var(--solo-text-muted);
}

.nav-links {
  display: flex;
  align-items: center;
  gap: 24px;
}

.nav-links a {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  text-decoration: none;
  transition: color 0.15s ease;
}

.nav-links a:hover {
  color: var(--solo-primary);
}

.nav-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mobile-menu-btn {
  display: none;
  width: 36px;
  height: 36px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: transparent;
  color: var(--solo-text-primary);
  font-size: 18px;
  cursor: pointer;
}

.mobile-drawer-backdrop {
  position: fixed;
  inset: 56px 0 0;
  background: rgba(24, 34, 48, 0.36);
  z-index: 99;
}

.mobile-drawer {
  background: var(--solo-bg-card);
  border-bottom: 1px solid var(--solo-border);
  padding: 16px 20px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.mobile-drawer a {
  font-size: 15px;
  font-weight: 600;
  color: var(--solo-text-primary);
  text-decoration: none;
  padding: 8px 4px;
}

.mobile-cta-btn {
  margin-top: 4px;
  height: 42px;
  border: none;
  border-radius: var(--solo-radius);
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
}

/* 第 1 屏 Hero */
.hero {
  background: linear-gradient(180deg, var(--solo-bg-blue-soft) 0%, var(--solo-bg-card) 100%);
  border-bottom: 1px solid var(--solo-border);
  padding: 68px 20px 64px;
}

.hero-inner {
  max-width: 920px;
  margin: 0 auto;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.hero-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 14px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  color: var(--solo-primary);
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 20px;
  box-shadow: var(--solo-shadow-sm);
}

.hero-title {
  margin: 0 0 14px;
  font-size: 48px;
  line-height: 1.2;
  font-weight: 800;
  letter-spacing: -0.8px;
  color: var(--solo-text-primary);
}

.title-highlight {
  color: var(--solo-primary);
}

.br-mobile {
  display: none;
}

.hero-subline {
  margin: 0 0 14px;
  font-size: 20px;
  font-weight: 700;
  line-height: 1.5;
  color: var(--solo-text-primary);
}

.hero-sub {
  margin: 0 0 32px;
  max-width: 780px;
  font-size: 15.5px;
  line-height: 1.75;
  color: var(--solo-text-secondary);
}

.hero-cta {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 14px;
  margin-bottom: 36px;
}

.primary-cta-btn {
  height: 46px;
  padding: 0 8px 0 22px;
  border: none;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  font-size: 14.5px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  box-shadow: var(--solo-shadow);
  transition: background-color 0.2s ease, transform 0.15s ease;
}

.primary-cta-btn:hover {
  background: var(--solo-primary-dark);
  transform: translateY(-1px);
}

.btn-arrow {
  width: 30px;
  height: 30px;
  border-radius: var(--solo-radius-pill);
  background: rgba(255, 255, 255, 0.2);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.secondary-cta-btn {
  height: 46px;
  padding: 0 20px;
  border-radius: var(--solo-radius-pill);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-size: 14.5px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  transition: background-color 0.2s ease, border-color 0.2s ease;
}

.secondary-cta-btn:hover {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-primary);
}

.hero-metrics {
  display: inline-flex;
  align-items: center;
  gap: 24px;
  padding: 14px 28px;
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  box-shadow: var(--solo-shadow-sm);
}

.metric-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.metric-item b {
  font-size: 16px;
  color: var(--solo-text-primary);
}

.metric-item span {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.metric-divider {
  width: 1px;
  height: 28px;
  background: var(--solo-border);
}

/* 通用分区 */
.section {
  padding: 68px 20px;
}

.section-inner {
  max-width: 1120px;
  margin: 0 auto;
}

.section-top {
  text-align: center;
  margin-bottom: 40px;
}

.section-tag {
  margin: 0 0 8px;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 1.4px;
  color: var(--solo-primary);
}

.section-headline {
  margin: 0 0 10px;
  font-size: 28px;
  font-weight: 800;
  color: var(--solo-text-primary);
  letter-spacing: -0.4px;
}

.section-subtitle {
  margin: 0;
  font-size: 15px;
  color: var(--solo-text-secondary);
}

/* 第 2 屏：对比卡片 */
.section-compare {
  background: var(--solo-bg-page);
}

.compare-grid {
  display: grid;
  grid-template-columns: 0.9fr 1.15fr;
  gap: 24px;
  align-items: stretch;
}

.delivery-card {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 24px;
  display: flex;
  flex-direction: column;
  gap: 18px;
  box-shadow: var(--solo-shadow-sm);
}

.solo-card {
  border-color: var(--solo-primary);
  box-shadow: var(--solo-shadow);
}

.delivery-head {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.delivery-head h3 {
  margin: 0;
  font-size: 19px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.delivery-badge {
  align-self: flex-start;
  font-size: 11.5px;
  font-weight: 700;
  padding: 3px 9px;
  border-radius: var(--solo-radius-sm);
}

.delivery-badge.legacy {
  background: var(--solo-neutral-bg);
  color: var(--solo-neutral);
}

.delivery-badge.solo {
  background: var(--solo-info-bg);
  color: var(--solo-primary);
}

/* 微信群模拟 */
.wechat-mock {
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  padding: 18px 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  flex: 1;
  justify-content: center;
}

.wechat-msg {
  display: flex;
  align-items: flex-start;
  gap: 10px;
}

.wechat-msg.boss {
  justify-content: flex-end;
}

.wx-avatar {
  width: 32px;
  height: 32px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-border);
  color: var(--solo-text-secondary);
  font-size: 12px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.boss-av {
  background: var(--solo-info-bg);
  color: var(--solo-primary);
}

.wx-bubble {
  max-width: 82%;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  padding: 10px 12px;
  font-size: 13px;
  line-height: 1.55;
  color: var(--solo-text-primary);
}

.wx-bubble p {
  margin: 0;
}

.boss-bubble {
  background: var(--solo-income-bg);
  border-color: var(--solo-border-light);
}

.wx-file {
  margin-top: 8px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  padding: 4px 8px;
  border-radius: var(--solo-radius-sm);
}

/* 一页纸月报模拟 */
.report-mock {
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.report-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--solo-border-light);
}

.report-header b {
  display: block;
  font-size: 13.5px;
  color: var(--solo-text-primary);
}

.report-header span {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.report-tag {
  flex-shrink: 0;
  font-size: 11px;
  font-weight: 700;
  color: var(--solo-income);
  background: var(--solo-income-bg);
  padding: 2px 8px;
  border-radius: var(--solo-radius-sm);
}

.report-kpis {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 10px;
}

.r-kpi {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.r-kpi span {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.r-kpi b {
  font-size: 18px;
  font-weight: 800;
  color: var(--solo-text-primary);
  font-family: var(--solo-font-mono);
}

.text-income {
  color: var(--solo-income) !important;
}

.text-warning {
  color: var(--solo-warning) !important;
}

.threshold-box {
  background: var(--solo-warning-bg);
  border: 1px solid var(--solo-warning-border);
  border-radius: var(--solo-radius);
  padding: 10px 12px;
}

.threshold-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--solo-warning);
  margin-bottom: 6px;
}

.threshold-bar {
  height: 7px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-card);
  overflow: hidden;
  margin-bottom: 6px;
}

.threshold-fill {
  height: 100%;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-warning);
}

.threshold-tip {
  margin: 0;
  font-size: 11.5px;
  color: var(--solo-warning);
  display: flex;
  align-items: center;
  gap: 4px;
}

.report-alerts {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.r-alert {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}

.r-alert i {
  color: var(--solo-income);
  font-size: 14px;
  margin-top: 2px;
  flex-shrink: 0;
}

.delivery-notes {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.delivery-notes li {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 13px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}

.delivery-notes li i {
  color: var(--solo-expense);
  font-size: 15px;
  margin-top: 1px;
  flex-shrink: 0;
}

.solo-notes li i {
  color: var(--solo-income);
}

/* 第 3 屏：三端协同 */
.section-workflow {
  background: var(--solo-bg-card);
  border-top: 1px solid var(--solo-border);
  border-bottom: 1px solid var(--solo-border);
}

.steps-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 20px;
  margin-bottom: 28px;
}

.step-card {
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 24px 20px;
  display: flex;
  flex-direction: column;
}

.step-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
}

.step-icon {
  width: 42px;
  height: 42px;
  border-radius: var(--solo-radius);
  background: var(--solo-info-bg);
  color: var(--solo-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
}

.step-num {
  font-family: var(--solo-font-mono);
  font-size: 13px;
  font-weight: 800;
  color: var(--solo-text-muted);
}

.step-card h3 {
  margin: 0 0 10px;
  font-size: 17px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.4;
}

.step-card p {
  margin: 0 0 18px;
  font-size: 13.5px;
  line-height: 1.65;
  color: var(--solo-text-secondary);
  flex: 1;
}

.step-points {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.step-point {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-primary);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-sm);
  padding: 6px 10px;
}

.step-point i {
  color: var(--solo-income);
}

.trust-row {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 16px;
}

.trust-item {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 16px 18px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}

.trust-item i {
  font-size: 20px;
  color: var(--solo-primary);
  margin-top: 2px;
  flex-shrink: 0;
}

.trust-item b {
  display: block;
  font-size: 14px;
  color: var(--solo-text-primary);
  margin-bottom: 4px;
}

.trust-item p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}

/* 第 4 屏：合作收口与页脚 */
.section-contact {
  padding: 64px 20px 0;
  background: var(--solo-bg-page);
}

.contact-card {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 36px 40px;
  display: grid;
  grid-template-columns: 1.35fr 0.65fr;
  gap: 36px;
  align-items: center;
  box-shadow: var(--solo-shadow);
  margin-bottom: 48px;
}

.contact-tag {
  display: inline-block;
  font-size: 12px;
  font-weight: 700;
  color: var(--solo-primary);
  background: var(--solo-info-bg);
  padding: 4px 10px;
  border-radius: var(--solo-radius-sm);
  margin-bottom: 14px;
}

.contact-left h2 {
  margin: 0 0 12px;
  font-size: 26px;
  font-weight: 800;
  color: var(--solo-text-primary);
  line-height: 1.3;
}

.contact-desc {
  margin: 0 0 24px;
  font-size: 14.5px;
  line-height: 1.7;
  color: var(--solo-text-secondary);
}

.contact-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.contact-right {
  display: flex;
  justify-content: center;
}

.qr-card {
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 16px;
  text-align: center;
  width: 210px;
}

.qr-img {
  width: 176px;
  height: 176px;
  object-fit: contain;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  display: block;
  margin: 0 auto 10px;
}

.qr-caption b {
  display: block;
  font-size: 13.5px;
  color: var(--solo-text-primary);
}

.qr-caption span {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

/* 页脚 */
.site-footer {
  border-top: 1px solid var(--solo-border);
  padding: 28px 0 24px;
}

.footer-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  flex-wrap: wrap;
}

.footer-brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.footer-logo {
  width: 30px;
  height: 30px;
  border-radius: var(--solo-radius);
}

.footer-brand b {
  display: block;
  font-size: 14px;
  color: var(--solo-text-primary);
}

.footer-brand p {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.footer-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 16px 20px;
}

.footer-nav a {
  font-size: 13px;
  color: var(--solo-text-secondary);
  text-decoration: none;
}

.footer-nav a:hover {
  color: var(--solo-primary);
}

.footer-sub {
  margin-top: 20px;
  padding-top: 14px;
  border-top: 1px solid var(--solo-border-light);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.footer-filings {
  display: flex;
  gap: 16px;
}

.footer-sub a {
  color: var(--solo-text-muted);
  text-decoration: none;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

/* 响应式 */
@media (max-width: 960px) {
  .compare-grid,
  .steps-grid,
  .trust-row,
  .contact-card {
    grid-template-columns: 1fr;
  }

  .contact-card {
    padding: 28px 22px;
  }
}

@media (max-width: 768px) {
  .nav-links,
  .desktop-action-btn {
    display: none;
  }

  .mobile-menu-btn {
    display: inline-flex;
  }

  .hero {
    padding: 40px 16px 44px;
  }

  .hero-title {
    font-size: 30px;
  }

  .br-mobile {
    display: inline;
  }

  .hero-subline {
    font-size: 16.5px;
  }

  .hero-sub {
    font-size: 14px;
  }

  .hero-metrics {
    width: 100%;
    box-sizing: border-box;
    flex-direction: column;
    gap: 12px;
    padding: 16px;
  }

  .metric-divider {
    width: 100%;
    height: 1px;
  }

  .section {
    padding: 44px 16px;
  }

  .section-headline {
    font-size: 22px;
  }

  .report-kpis {
    grid-template-columns: 1fr;
  }

  .threshold-head {
    flex-direction: column;
    align-items: flex-start;
  }

  .primary-cta-btn,
  .secondary-cta-btn {
    width: 100%;
    justify-content: center;
  }

  .footer-inner,
  .footer-sub {
    flex-direction: column;
    text-align: center;
  }

  .footer-brand {
    flex-direction: column;
  }
}
</style>
