/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ilfa: {
          navy: '#1B365D',
          teal: '#007A7A',
          mint: '#E6F4F1',
        },
      },
    },
  },
  plugins: [],
};
