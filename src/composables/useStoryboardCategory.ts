import { computed, reactive, ref, watch } from 'vue'
import type { StoryboardCategoryOption } from '../types'

export function useStoryboardCategory(genres: () => StoryboardCategoryOption[]) {
  const genre = ref('')
  const secondary = ref('')
  const tertiary = ref('')
  const genreOption = computed(() => genres().find((item) => item.value === genre.value))
  const secondaryOptions = computed(() => genreOption.value?.children ?? [])
  const secondaryOption = computed(() =>
    secondaryOptions.value.find((item) => item.value === secondary.value),
  )
  const tertiaryOptions = computed(() => secondaryOption.value?.children ?? [])
  const tertiaryOption = computed(() =>
    tertiaryOptions.value.find((item) => item.value === tertiary.value),
  )
  const castPolicy = computed(
    () =>
      tertiaryOption.value?.castPolicy ??
      secondaryOption.value?.castPolicy ??
      genreOption.value?.castPolicy ??
      'optional_random',
  )
  watch(genre, () => {
    secondary.value = secondaryOptions.value[0]?.value ?? ''
    tertiary.value = secondaryOptions.value[0]?.children?.[0]?.value ?? ''
  })
  watch(secondary, () => {
    tertiary.value = tertiaryOptions.value[0]?.value ?? ''
  })

  const labels = computed(() => ({
    genre: genreOption.value?.label ?? genre.value,
    secondaryCategory: secondary.value
      ? (secondaryOption.value?.label ?? secondary.value)
      : undefined,
    tertiaryCategory: tertiary.value ? (tertiaryOption.value?.label ?? tertiary.value) : undefined,
  }))
  const reset = () => {
    const first = genres()[0]
    genre.value = first?.value ?? ''
    secondary.value = first?.children?.[0]?.value ?? ''
    tertiary.value = first?.children?.[0]?.children?.[0]?.value ?? ''
  }
  return reactive({
    genre,
    secondary,
    tertiary,
    genres: computed(genres),
    secondaryOptions,
    tertiaryOptions,
    castPolicy,
    labels,
    reset,
    complete: computed(
      () => !!genre.value && (!secondaryOptions.value.length || !!secondary.value),
    ),
  })
}
export type StoryboardCategorySelection = ReturnType<typeof useStoryboardCategory>
