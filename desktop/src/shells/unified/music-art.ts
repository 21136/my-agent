export const musicArt = `<svg width="320" height="267" style="max-width:100%;height:auto" aria-hidden="true" focusable="false" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 400" fill="none">
  <defs>
    <linearGradient id="music-art-case" x1="96" y1="188" x2="387" y2="344" gradientUnits="userSpaceOnUse">
      <stop stop-color="#E9DDFB"/><stop offset=".48" stop-color="#C8B3EB"/><stop offset="1" stop-color="#9C83CA"/>
    </linearGradient>
    <linearGradient id="music-art-front" x1="112" y1="304" x2="364" y2="366" gradientUnits="userSpaceOnUse">
      <stop stop-color="#D8C7F3"/><stop offset="1" stop-color="#A38BCF"/>
    </linearGradient>
    <linearGradient id="music-art-lid" x1="120" y1="190" x2="365" y2="300" gradientUnits="userSpaceOnUse">
      <stop stop-color="#F8F1FF" stop-opacity=".8"/><stop offset="1" stop-color="#B9A2E2" stop-opacity=".46"/>
    </linearGradient>
    <radialGradient id="music-art-vinyl" cx="0" cy="0" r="1" gradientTransform="matrix(0 112 -112 0 239 191)" gradientUnits="userSpaceOnUse">
      <stop stop-color="#443050"/><stop offset=".62" stop-color="#292035"/><stop offset="1" stop-color="#171522"/>
    </radialGradient>
    <linearGradient id="music-art-pink" x1="218" y1="160" x2="263" y2="221" gradientUnits="userSpaceOnUse">
      <stop stop-color="#FFB0C8"/><stop offset="1" stop-color="#E96F9A"/>
    </linearGradient>
    <linearGradient id="music-art-metal" x1="314" y1="116" x2="359" y2="226" gradientUnits="userSpaceOnUse">
      <stop stop-color="#FFF"/><stop offset=".35" stop-color="#AAB1C5"/><stop offset=".62" stop-color="#F5F4FF"/><stop offset="1" stop-color="#747B91"/>
    </linearGradient>
    <radialGradient id="music-art-glow" cx="0" cy="0" r="1" gradientTransform="matrix(0 68 -112 0 240 291)" gradientUnits="userSpaceOnUse">
      <stop stop-color="#8D68B8" stop-opacity=".22"/><stop offset="1" stop-color="#8D68B8" stop-opacity="0"/>
    </radialGradient>
    <filter id="music-art-shadow" x="67" y="88" width="351" height="302" color-interpolation-filters="sRGB" filterUnits="userSpaceOnUse">
      <feGaussianBlur stdDeviation="10"/>
    </filter>
  </defs>

  <!-- soft grounding shadow -->
  <ellipse cx="241" cy="350" rx="158" ry="19" fill="#50366E" opacity=".18" filter="url(#music-art-shadow)"/>
  <ellipse cx="239" cy="290" rx="142" ry="88" fill="url(#music-art-glow)"/>

  <!-- floating musical notes and tiny stardust -->
  <g fill="#A787D4">
    <path d="M90 146v-20.8l16-3.7v18.2c0 4.5-3.7 7.4-8.1 7.4-3.6 0-5.9-2-5.9-4.9 0-3.2 2.9-5.5 7-5.5.8 0 1.6.1 2.3.4v-9.2l-8 1.9v15.2c0 4.4-3.6 7.1-7.8 7.1-3.4 0-5.5-1.8-5.5-4.5 0-3.1 2.7-5.2 6.7-5.2 1.2 0 2.3.2 3.3.6Z"/>
    <path d="M390 161v-16l12-2.8v14c0 3.5-2.8 5.7-6.2 5.7-2.7 0-4.5-1.5-4.5-3.8 0-2.4 2.2-4.2 5.4-4.2.6 0 1.2.1 1.8.3v-7l-6.1 1.4v11.7c0 3.4-2.8 5.4-6 5.4-2.6 0-4.2-1.4-4.2-3.5 0-2.4 2.1-4 5.1-4 .9 0 1.8.2 2.5.5Z"/>
  </g>
  <g stroke="#D8B5E9" stroke-linecap="round">
    <path d="M128 92v11M122.5 97.5h11M374 92v9M369.5 96.5h9M71 219v7M67.5 222.5h7M416 244v8M412 248h8" stroke-width="1.6"/>
    <path d="m113 176 1.5 3.5L118 181l-3.5 1.5L113 186l-1.5-3.5L108 181l3.5-1.5L113 176Z" fill="#F7D6E8" stroke="none"/>
    <circle cx="397" cy="116" r="2" fill="#EAA8CF" stroke="none"/>
    <circle cx="75" cy="180" r="1.5" fill="#D4B4E7" stroke="none"/>
    <circle cx="350" cy="77" r="1.5" fill="#E8C6EA" stroke="none"/>
  </g>

  <!-- turntable plinth -->
  <path d="M103 231.5c0-8.3 6.7-15 15-15h245c8.3 0 15 6.7 15 15v87.1c0 7.2-5.1 13.4-12.1 14.7l-121.4 22.9a28 28 0 0 1-10.3 0l-119-22.6c-7.1-1.3-12.2-7.5-12.2-14.7v-87.4Z" fill="url(#music-art-case)" stroke="#8E79B8" stroke-width="1.5"/>
  <path d="M104 305.5 236 330c4.1.8 8.3.8 12.4 0l128.6-24.3v13c0 7.2-5.1 13.3-12.1 14.7l-121.4 22.8a28 28 0 0 1-10.3 0l-119-22.5c-7.1-1.4-12.2-7.6-12.2-14.8v-13.4Z" fill="url(#music-art-front)"/>
  <path d="m114 324 120.8 22.8c4.1.8 8.3.8 12.4 0L365 324" stroke="#F9F1FF" stroke-opacity=".62" stroke-width="2" stroke-linecap="round"/>
  <path d="m126 338 93 17.6M351 337l-57 10.8" stroke="#8F78B7" stroke-opacity=".3" stroke-width="1.2" stroke-linecap="round"/>
  <path d="M128 350v7M352 350v7" stroke="#796897" stroke-width="4" stroke-linecap="round"/>

  <!-- platter and record -->
  <ellipse cx="239.5" cy="222" rx="116.5" ry="69" fill="#8E78B0" opacity=".35"/>
  <ellipse cx="239" cy="213" rx="108" ry="64" fill="#B9A7D8" stroke="#F3E9FF" stroke-width="2"/>
  <ellipse cx="239" cy="207" rx="100" ry="58" fill="url(#music-art-vinyl)" stroke="#5D4D6A" stroke-width="1.2"/>
  <ellipse cx="239" cy="207" rx="90" ry="52" stroke="#A68DB6" stroke-opacity=".23"/>
  <ellipse cx="239" cy="207" rx="81" ry="47" stroke="#BDA6C7" stroke-opacity=".16"/>
  <ellipse cx="239" cy="207" rx="71" ry="41" stroke="#D6B9D0" stroke-opacity=".18"/>
  <ellipse cx="239" cy="207" rx="59" ry="34" stroke="#A98CA7" stroke-opacity=".2"/>
  <path d="M155 187c15-20 43-33 75-34" stroke="#D8C6E2" stroke-opacity=".28" stroke-width="2" stroke-linecap="round"/>
  <path d="M172 238c18 12 43 19 67 19" stroke="#B7A1C1" stroke-opacity=".18" stroke-width="2" stroke-linecap="round"/>
  <ellipse cx="239" cy="207" rx="26" ry="15.2" fill="url(#music-art-pink)" stroke="#FFC9D9" stroke-width="1.5"/>
  <ellipse cx="239" cy="207" rx="18.5" ry="10.7" stroke="#FFF1F6" stroke-opacity=".65"/>
  <circle cx="239" cy="207" r="3.3" fill="#FFF7FA" stroke="#C75D88" stroke-width="1"/>
  <path d="M224 201c4-3 9-4.5 14-4.7" stroke="#FFF" stroke-opacity=".65" stroke-width="1.4" stroke-linecap="round"/>

  <!-- chrome tonearm, pivot and stylus -->
  <ellipse cx="347" cy="151" rx="19" ry="11" fill="#79658F" opacity=".25"/>
  <circle cx="347" cy="145" r="15" fill="url(#music-art-case)" stroke="#8873A8" stroke-width="1.5"/>
  <circle cx="347" cy="145" r="8.5" fill="url(#music-art-metal)" stroke="#73798C" stroke-width="1"/>
  <circle cx="347" cy="145" r="3.2" fill="#F9F9FF"/>
  <path d="M347 145 320 164 296 208" stroke="#6B5A78" stroke-opacity=".25" stroke-width="9" stroke-linecap="round"/>
  <path d="M347 145 320 164 296 208" stroke="url(#music-art-metal)" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>
  <path d="m343 147-21 16M317 169l-17 31" stroke="#FFF" stroke-opacity=".9" stroke-width="1.5" stroke-linecap="round"/>
  <path d="m296 208-10 9 2 6 11-8" fill="#E6E3F1" stroke="#7C8093" stroke-width="1.2" stroke-linejoin="round"/>
  <path d="m288 221-3 4" stroke="#FFF" stroke-width="1.2" stroke-linecap="round"/>
  <circle cx="347" cy="145" r="21" stroke="#F8F1FF" stroke-opacity=".42" stroke-width="1.2"/>

  <!-- subtle controls and crafted highlights -->
  <circle cx="128" cy="290" r="10" fill="#B19BCD" stroke="#F1E8FF" stroke-width="1.4"/>
  <circle cx="128" cy="290" r="5.3" fill="#EAE0F8" stroke="#8A76A9" stroke-width="1"/>
  <path d="M126 287.5a3.5 3.5 0 0 1 4.5 0" stroke="#FFF" stroke-opacity=".9" stroke-width="1.2" stroke-linecap="round"/>
  <circle cx="151" cy="294" r="3" fill="#F9E8FA" stroke="#9B83B8" stroke-width="1"/>
  <circle cx="165" cy="297" r="3" fill="#F9E8FA" stroke="#9B83B8" stroke-width="1"/>
  <path d="M109 239c4-9 12-14 22-15" stroke="#FFF" stroke-opacity=".78" stroke-width="2" stroke-linecap="round"/>
  <path d="M376 239v42" stroke="#F7EDFF" stroke-opacity=".35" stroke-width="1.2"/>

  <!-- glints -->
  <g fill="#FFF9FF">
    <path d="m367 183 2.2 5.2 5.3 2.1-5.3 2.2-2.2 5.2-2.1-5.2-5.2-2.2 5.2-2.1 2.1-5.2Z" opacity=".9"/>
    <path d="m96 265 1.5 3.6 3.6 1.4-3.6 1.5-1.5 3.6-1.4-3.6-3.6-1.5 3.6-1.4 1.4-3.6Z" opacity=".8"/>
    <circle cx="324" cy="111" r="1.6"/><circle cx="83" cy="108" r="1.3"/>
  </g>
</svg>`;
