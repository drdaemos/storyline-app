<script setup lang="ts">
import { RouterView } from 'vue-router'
import AuthGate from '@/auth/AuthGate.vue'
</script>

<template>
  <AuthGate>
    <RouterView v-slot="{ Component, route }">
      <component :is="Component" :key="String(route.params.name ?? route.name ?? '')" />
    </RouterView>
  </AuthGate>
</template>
