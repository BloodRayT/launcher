module.exports = {
  content: ['./src/index.html', './src/*.js'],
  theme: {
    extend: {
      colors: {
        emerald: {
          300: 'rgb(var(--accent-soft-rgb) / <alpha-value>)',
          400: 'rgb(var(--accent-soft-rgb) / <alpha-value>)',
          500: 'rgb(var(--accent-rgb) / <alpha-value>)',
        },
      },
    },
  },
  plugins: [],
};
