<script setup lang="ts">
import ImageZoom from './ImageZoom.vue'
import type { VideoBillingDetail } from '../api/adminVideoBilling'
defineProps<{ references: VideoBillingDetail['references'] }>()
const isImage = (type: string, url: string) =>
  type.includes('图片') || type === 'image' || /\.(png|jpe?g|webp|gif)(\?|$)/i.test(url)
</script>

<template>
  <section>
    <h3>参考素材</h3>
    <div class="references">
      <article v-for="reference in references" :key="reference.label + reference.url">
        <a :href="reference.url" target="_blank" rel="noopener noreferrer">
          <img
            v-if="isImage(reference.type, reference.url)"
            :src="reference.url"
            :alt="reference.label"
          />
          <span v-else class="media-link">打开{{ reference.type }}</span>
        </a>
        <ImageZoom
          v-if="isImage(reference.type, reference.url)"
          :src="reference.url"
          :alt="reference.label"
        />
        <b>{{ reference.label }}</b>
        <small>{{ reference.type }}</small>
        <small v-if="reference.providerUrl" class="provider-reference">
          供应商引用：{{ reference.providerUrl }}
        </small>
      </article>
    </div>
    <p v-if="!references.length" class="empty">本次生成没有参考素材</p>
  </section>
</template>

<style scoped>
h3,
h4,
p {
  margin: 0;
}
section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.references {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}
.references article {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.references a {
  display: flex;
  align-items: center;
  justify-content: center;
  aspect-ratio: 1;
  background: var(--surface-muted);
  border-radius: var(--radius-sm);
  overflow: hidden;
}
.references img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.media-link {
  color: var(--primary);
}
.provider-reference {
  overflow-wrap: anywhere;
}
@media (max-width: 700px) {
  .references {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
