import { musicArt } from './music-art.ts';

const moods = ['专注学习', '日系轻音乐', '雨夜爵士', '钢琴独奏'];

export function renderMusicPanel(): string {
  return `<div class="music-page">
    <p class="music-feedback" role="status" aria-live="polite"></p>
    <div class="music-empty-state" data-music-empty-state aria-hidden="true">${musicArt}</div>
    <header class="music-page-heading"><h1 id="music-page-heading">开始听点喜欢的</h1></header>
    <form class="music-search-form" data-music-search-form>
      <label class="music-search-box" for="music-search-query">
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10.8" cy="10.8" r="6.8"></circle><path d="m16 16 4.2 4.2"></path></svg>
        <input id="music-search-query" name="query" type="search" aria-label="输入歌名或歌手" maxlength="200" placeholder="输入歌名或歌手" autocomplete="off" />
      </label>
      <button class="music-search-submit" type="submit">搜索 B 站</button>
    </form>
    <div class="music-moods" role="group" aria-label="填入搜索关键词">
      ${moods.map(mood => `<button type="button" data-music-mood="${mood}">${mood}</button>`).join('')}
    </div>
    <div class="music-web-slot" data-music-web-slot hidden aria-label="B 站搜索结果与播放器"></div>
  </div>`;
}

export function bindMusicSuggestions(panel: HTMLElement): void {
  panel.addEventListener('click', event => {
    const mood = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-music-mood]')?.dataset.musicMood : undefined;
    const input = panel.querySelector<HTMLInputElement>('#music-search-query');
    if (!input || !mood || !moods.includes(mood)) return;
    input.value = mood;
    input.focus();
    input.select();
    const feedback = panel.querySelector<HTMLElement>('.music-feedback');
    if (feedback) feedback.textContent = '';
  });
}
