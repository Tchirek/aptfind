/**
 * 片区：网址 ?site=suining 进遂宁·河东，其他（含没有参数）一律是狮子山。
 * 数据目录：狮子山在 public/data/ 下，其余片区在 public/data/<slug>/ 下。
 */

export type SiteKey = 'shizishan' | 'suining';

export interface SiteInfo {
  key: SiteKey;
  /** 图层选单里的短名 */
  label: string;
  /** public/ 下的数据目录 */
  dataDir: string;
  /** 浏览器标题 */
  title: string;
  /** <meta name="description"> */
  description: string;
}

export const SITES: Record<SiteKey, SiteInfo> = {
  shizishan: {
    key: 'shizishan',
    label: '狮子山',
    dataDir: 'data/',
    title: 'aptfind · 狮子山',
    description: 'aptfind：成都狮子山片区租房选房——逐窗日照、步行与地铁可达范围、宜居评分。',
  },
  suining: {
    key: 'suining',
    label: '遂宁·河东',
    dataDir: 'data/suining/',
    title: 'aptfind · 遂宁河东',
    description:
      'aptfind：遂宁河东新区（四川师范大学遂宁校区一带）租房选房——逐窗日照、步行可达范围、宜居评分。',
  },
};

function siteFromLocation(): SiteKey {
  if (typeof location === 'undefined') return 'shizishan';
  return new URLSearchParams(location.search).get('site') === 'suining' ? 'suining' : 'shizishan';
}

export const SITE_KEY: SiteKey = siteFromLocation();
export const SITE: SiteInfo = SITES[SITE_KEY];

/** 切换片区的链接：狮子山不带参数，刷新后按新片区加载数据 */
export function siteHref(key: SiteKey): string {
  const url = new URL(location.href);
  if (key === 'shizishan') url.searchParams.delete('site');
  else url.searchParams.set('site', key);
  return `${url.pathname}${url.search}${url.hash}`;
}
