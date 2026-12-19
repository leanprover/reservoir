// https://nuxt.com/docs/api/configuration/nuxt-config
export default defineNuxtConfig({
  app: {
    head: {
      script: [
        {
          src: 'https://plausible.io/js/pa-RTua_4FfKHhfAvAc3liZd.js',
          async: true,
        },
        {
          textContent: 'window.plausible=window.plausible||function(){(plausible.q=plausible.q||[]).push(arguments)},plausible.init=plausible.init||function(i){plausible.o=i||{}};plausible.init()',
        }
      ],
    },
  },
  devtools: { enabled: true },
  typescript: { strict: true },
  build: {
    transpile: ['primevue'],
  },
  modules: [
    'unplugin-icons/nuxt',
    '@nuxtjs/seo',
    ['nuxt-svgo', {
      autoImportPath: false,
    }],
    ['@nuxtjs/critters', {
      config: {
        preload: "swap",
        pruneSource: true,
        reduceInlineStyles: false, // `true` breaks fonts
      }
    }],
    ['@nuxtjs/google-fonts', {
      families: {
        'Merriweather': [400, 700],
        'Open+Sans': [400, 700],
        'Source+Code+Pro': [400],
      },
      display: 'swap',
      download: true,
    }],
  ],
  // Nuxt fetches the payload of a page it is told is prerendered, as each of the site's is
  routeRules: { '/**': { prerender: true } },
  nitro: {
    prerender: {
      failOnError: true,
      autoSubfolderIndex: false,
      routes: ["/"],
      // routes with a query are never written to disk
      ignore: [/\?/],
    },
    hooks: {
      // the sitemap module lists what a route's `_sitemap` says
      'prerender:generate'(route: { route: string, fileName?: string, _sitemap?: object }) {
        // a route is named by its decoded path, which a sitemap must not list as is
        if (route.fileName?.endsWith('.html')) {
          route._sitemap = { ...route._sitemap, loc: encodeURI(route.route) }
        }
      },
    },
  },
  site: {
    url: 'https://reservoir.lean-lang.org',
    name: 'Reservoir',
    description:
      "Reservoir is the package registry for Lake, the build system and " +
      "package manager of the Lean programming language and theorem prover.",
    titleSeparator: '|',
    defaultLocale: 'en-US',
  },
  linkChecker: {
    failOnError: false,
    fetchRemoteUrls: false,
    skipInspections: ['link-text', 'absolute-site-urls'],
    // a link with a query leads to a route that is not prerendered
    // (a pattern is accepted, though the option's type lists only strings)
    excludeLinks: [/\?/ as unknown as string],
  },
  ogImage: {
    runtimeCacheStorage: false,
    fonts: [ 'Merriweather:400', 'Merriweather:700', 'Open+Sans:400' ],
  },
  vite: {
    build: {
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (id.includes('mathjax')) {
              return 'mathjax';
            }
          }
        }
      }
    },
    css: {
      preprocessorOptions: {
        scss: {
          api: 'modern-compiler'
        }
      }
    }
  }
})
